"""Dataset caption editing and the local/LLM tagging workspace."""

import shutil
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from PySide6.QtCore import QItemSelection, QItemSelectionModel, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QLineEdit, QListView, QListWidget,
                               QListWidgetItem, QMenu, QPlainTextEdit, QProgressBar, QSlider,
                               QSizePolicy, QSplitter, QStackedWidget, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem, QTabWidget, QWidget)

import tagger_engine
from library import IMAGE_EXTENSIONS, Photo, name_order, scan
from model_download import DownloadProgress, ModelDownload
from tag_editor import TAG_ORDERS, read_captions, sorted_tags, split_tags, write_captions

from .dialogs import choose_directory, prepare_dialog
from .image_viewer import ImageViewer
from .theme import mono
from .widgets import (Cards, Disclosure, Entry, Preview, SearchField, Segments, button, card,
                      combo, error_dialog, field, label, labelled, layout, number, panel,
                      repolish, row, rule, scroll, select)

MODEL_LABELS = (
    ("WD14 EVA02-Large v3", "wd-eva02-large-tagger-v3"),
    ("WD14 SwinV2 v3", "wd-swinv2-tagger-v3"),
    ("WD14 ViT v3", "wd-vit-tagger-v3"),
    ("PixAI Tagger v1.0 · INT8", tagger_engine.PIXAI_V1),
    ("AnimeTIMM EVA02 Large · DBv4", tagger_engine.ANIMETIMM_EVA02),
)
CONFLICTS = (("跳过已有 · ignore", "ignore"), ("覆盖 · overwrite", "overwrite"),
             ("前置合并 · prepend", "prepend"), ("追加合并 · append", "append"))
TEMPLATES = (("自然语言 · natural-caption", "natural-caption"), ("动漫标签 · anime-tags", "anime-tags"),
             ("JSON 打标 · json-caption", "json-caption"))
SCOPES = (("单张当前图", "current"), ("已选图片", "selected"), ("当前筛选全部", "filtered"))


def check(text, checked=False):
    widget = QCheckBox(text)
    widget.setChecked(checked)
    return widget


def plain(placeholder="", height=64):
    item = QPlainTextEdit()
    item.setPlaceholderText(placeholder)
    item.setFixedHeight(height)
    return item


class FrequencyDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setWidth(min(size.width(), 216))
        size.setHeight(max(size.height(), 22))
        return size

    def paint(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        tag, separator, count = option.text.rpartition(" - ")
        suffix = separator + count
        space = option.rect.width() - 22 - option.fontMetrics.horizontalAdvance(suffix)
        option.text = option.fontMetrics.elidedText(tag, Qt.TextElideMode.ElideRight, max(0, space)) + suffix
        option.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)


class TaggerStudio(QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.folder = None
        self.path = None
        self.image_viewer = None
        self.wanted = None
        self.photos = []
        self.filtered = []
        self.originals = {}
        self.drafts = {}
        self.unreadable = {}
        self.revision = 0
        self.busy = False
        self.loading = False
        self.refreshing = False
        self.cancel_event = None
        self.model_download = None
        self.download_file = None
        self.download_active = False
        self.last_result = None
        self.trial_caption = None
        self.controls = {}
        self.tag_anchors = {}
        self.filter_tag_buttons = []
        self.frequency_items = {}
        self.frequency_tags = []
        self.llm_catalog = {}
        self.catalog_revision = 0
        self.catalog_status = ""
        self.effort_preferences = {}
        self.wd_identifier = MODEL_LABELS[0][1]
        self.persist_timer = QTimer(self, interval=400, singleShot=True)
        self.persist_timer.timeout.connect(self.persist)
        self.filter_timer = QTimer(self, interval=125, singleShot=True)
        self.filter_timer.timeout.connect(self.apply_filter)
        self.stats_timer = QTimer(self, interval=200, singleShot=True)
        self.stats_timer.timeout.connect(self.refresh_counts)
        outer = layout(self, spacing=0)
        columns = QSplitter()
        outer.addWidget(columns, 1)
        columns.addWidget(self.build_dataset())
        columns.addWidget(self.build_workspace())
        columns.addWidget(self.build_engine())
        columns.setStretchFactor(1, 1)
        columns.setSizes([263, 697, 392])
        outer.addWidget(rule())
        outer.addWidget(self.build_execution())
        self.restore_config()
        self.connect_discovery_controls()
        self.wd_model.currentIndexChanged.connect(self.update_model_tooltip)
        self.controls["use_model_thresholds"].toggled.connect(self.update_model_tooltip)
        self.update_model_tooltip()
        self.update_actions()
        studio.library_changed.connect(self.refresh_folders)
        studio.settings_changed.connect(self.sync_global_fields)

    def build_dataset(self):
        widget = panel()
        widget.setMinimumWidth(226)
        widget.setMaximumWidth(345)
        box = layout(widget, margin=11, spacing=7)
        box.addLayout(row(label("数据集", "heading"), None, button("磁盘目录", self.choose_folder, glyph="folder")))
        self.folders = combo([("选择图库文件夹", None)])
        self.folders.currentIndexChanged.connect(self.folder_selected)
        box.addWidget(self.folders)
        self.recursive = check("递归子文件夹")
        self.recursive.toggled.connect(lambda _: self.reload())
        box.addWidget(self.recursive)
        box.addWidget(rule())
        self.contains = labelled(box, "包含标签", SearchField("逗号分隔多个标签"))
        self.combine = Segments([("全部满足 · AND", "and"), ("任一满足 · OR", "or")])
        box.addWidget(self.combine)
        self.exclude = labelled(box, "排除标签", SearchField("按完整标签排除"))
        self.txt_status = combo([("全部 TXT 状态", ""), ("仅有 TXT", "has"), ("缺少 TXT", "missing"),
                                 ("仅未保存", "dirty")])
        box.addWidget(self.txt_status)
        self.name_search = SearchField("搜索文件名")
        box.addWidget(self.name_search)
        box.addWidget(rule())
        self.dataset_count = label("0 张", "badge")
        box.addLayout(row(label("图片列表", "heading"), self.dataset_count, None,
                          button("全选", lambda: self.cards.selectAll(), role="quiet")))
        self.cards = Cards(self.studio.thumbs, "list", multi=True)
        self.cards.doubleClicked.connect(self.open_image_viewer)
        self.cards.selectionModel().currentChanged.connect(self.current_changed)
        self.cards.selectionModel().selectionChanged.connect(self.update_actions)
        box.addWidget(self.cards, 1)
        box.addWidget(label("Ctrl / Shift 多选  ·  橙点表示有草稿", "muted"))
        for item in (self.name_search, self.contains, self.exclude):
            item.textChanged.connect(self.schedule_filter)
        self.contains.textChanged.connect(self.update_tag_selection)
        self.contains.textEdited.connect(lambda _: self.tag_anchors.clear())
        self.combine.changed.connect(self.schedule_filter)
        self.txt_status.currentIndexChanged.connect(self.schedule_filter)
        return widget

    def build_workspace(self):
        widget = QWidget()
        box = layout(widget, margin=11, spacing=8)
        self.file_title = label("图片预览", "heading")
        self.file_meta = label("", "badge")
        self.zoom = button("100%", self.toggle_zoom, glyph="expand")
        self.gif = button("播放 GIF", lambda: self.preview.toggle_playback(), glyph="play")
        self.gif.hide()
        self.enlarge = button("查看大图", self.open_image_viewer, glyph="eye")
        box.addLayout(row(self.file_title, self.file_meta, None, self.gif, self.zoom, self.enlarge))
        self.preview = Preview(self.studio.thumbs)
        self.preview.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.preview.add_navigation(self.step_photo)
        for key, direction in ((Qt.Key.Key_Left, -1), (Qt.Key.Key_Right, 1)):
            shortcut = QShortcut(QKeySequence(key), self.preview, activated=lambda step=direction: self.step_photo(step))
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.preview.fit_changed.connect(lambda fit: self.zoom.setText("100%" if fit else "适应窗口"))
        self.preview.playback_changed.connect(lambda playing: self.gif.setText("暂停 GIF" if playing else "播放 GIF"))
        box.addWidget(self.preview, 5)
        editor = card()
        edit = layout(editor, margin=9, spacing=6)
        self.edit_mode = Segments([("标签胶囊", "chips"), ("TXT 原文", "raw")])
        self.draft_status = label("", "muted")
        edit.addLayout(row(label("标签编辑", "heading"), self.draft_status, None, self.edit_mode))
        self.edit_pages = QStackedWidget()
        self.edit_pages.setFixedHeight(111)
        self.edit_mode.changed.connect(lambda mode: self.edit_pages.setCurrentIndex(int(mode == "raw")))
        chips = QWidget()
        self.chips = QGridLayout(chips)
        self.chips.setContentsMargins(0, 0, 0, 0)
        self.chips.setSpacing(4)
        self.chips.setAlignment(Qt.AlignmentFlag.AlignTop)
        for col in range(4):
            self.chips.setColumnStretch(col, 1)
        self.chip_scroll = scroll(chips, "card")
        self.chip_scroll.setMinimumHeight(80)
        self.chip_scroll.setMaximumHeight(112)
        self.edit_pages.addWidget(self.chip_scroll)
        self.raw = plain("编辑标签或自然语言描述", 106)
        self.raw.textChanged.connect(self.raw_changed)
        self.edit_pages.addWidget(self.raw)
        edit.addWidget(self.edit_pages)
        self.new_tag = field("输入新标签，回车添加")
        self.new_tag.returnPressed.connect(self.add_tag)
        self.add_tag_button = button("添加", self.add_tag, glyph="plus")
        edit.addLayout(row(self.new_tag, self.add_tag_button))
        self.save_current = button("保存当前", lambda: self.save(False))
        self.save_all = button("保存全部未保存", lambda: self.save(True), glyph="check")
        self.save_all.setToolTip("Ctrl+S")
        self.revert = button("撤销修改", self.revert_current, glyph="undo")
        edit.addLayout(row(self.save_current, self.save_all, self.revert, None))
        box.addWidget(editor)
        details = QTabWidget()
        details.addTab(self.build_frequencies(), "词频统计")
        details.addTab(self.build_cleanup(), "批量清洗")
        self.stats_panel = Disclosure("目录词频与批量清洗", details, opened=True)
        box.addWidget(self.stats_panel, 2)
        return widget

    def build_frequencies(self):
        widget = QWidget()
        box = layout(widget, margin=3, spacing=5)
        self.freq_search = SearchField("搜索词频")
        self.freq_order = combo(TAG_ORDERS)
        box.addLayout(row(self.freq_search, self.freq_order))
        self.frequencies = QListWidget()
        self.frequencies.setObjectName("tagFrequencies")
        self.frequencies.setMinimumHeight(88)
        self.frequencies.setViewMode(QListView.ViewMode.IconMode)
        self.frequencies.setMovement(QListView.Movement.Static)
        self.frequencies.setFlow(QListView.Flow.LeftToRight)
        self.frequencies.setWrapping(True)
        self.frequencies.setResizeMode(QListView.ResizeMode.Adjust)
        self.frequencies.setLayoutMode(QListView.LayoutMode.Batched)
        self.frequencies.setBatchSize(150)
        self.frequencies.setSpacing(2)
        self.frequencies.setMouseTracking(True)
        self.frequencies.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.frequencies.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.frequencies.setItemDelegate(FrequencyDelegate(self.frequencies))
        self.frequencies.setSelectionMode(QListView.SelectionMode.NoSelection)
        self.frequencies.itemClicked.connect(self.choose_frequency)
        self.frequencies.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.frequencies.customContextMenuRequested.connect(self.frequency_menu)
        box.addWidget(self.frequencies, 1)
        self.freq_search.textChanged.connect(self.refresh_stats)
        self.freq_order.currentIndexChanged.connect(self.refresh_stats)
        self.counts = Counter()
        return widget

    def build_cleanup(self):
        widget = QWidget()
        content = QWidget()
        box = layout(content, margin=3, spacing=6)
        self.cleanup_range = combo(SCOPES[1:])
        self.cleanup_op = combo([("插入前缀", "prefix"), ("追加后缀", "suffix"), ("查找替换 / 删除", "replace"),
                                 ("去重", "dedupe"), ("下划线转空格", "spaces"), ("空格转下划线", "underscores"),
                                 ("按频率排序", "frequency"), ("按字母排序", "alphabetical")])
        box.addLayout(row(self.cleanup_range, self.cleanup_op))
        self.cleanup_input = field("前缀、后缀或待替换标签")
        self.cleanup_replacement = field("替换词，留空则删除")
        box.addLayout(row(self.cleanup_input, self.cleanup_replacement))
        self.cleanup_lock = check("锁定前缀顺序", True)
        self.apply_cleanup = button("应用到草稿", self.cleanup)
        box.addLayout(row(self.cleanup_lock, None, self.apply_cleanup))
        box.addStretch()
        layout(widget).addWidget(scroll(content, "bg"))
        return widget

    def add_control(self, key, widget):
        self.controls[key] = widget
        if isinstance(widget, QCheckBox):
            signal = widget.toggled
        elif isinstance(widget, QPlainTextEdit):
            signal = widget.textChanged
        elif isinstance(widget, QLineEdit):
            signal = widget.textChanged
        elif isinstance(widget, QComboBox):
            signal = widget.currentTextChanged if widget.isEditable() else widget.currentIndexChanged
        else:
            signal = widget.valueChanged
        signal.connect(lambda *_: self.persist_timer.start())
        return widget

    def build_engine(self):
        widget = panel()
        widget.setMinimumWidth(322)
        widget.setMaximumWidth(475)
        box = layout(widget, margin=11, spacing=9)
        box.addWidget(label("自动打标引擎", "heading"))
        self.engine = Segments([("本地标签模型", "wd"), ("LLM 自然语言 / API", "llm")])
        box.addWidget(self.engine)
        self.engine_pages = QStackedWidget()
        self.engine_pages.addWidget(scroll(self.build_wd()))
        self.engine_pages.addWidget(scroll(self.build_llm()))
        self.engine.changed.connect(self.engine_changed)
        box.addWidget(self.engine_pages, 1)
        return widget

    def engine_changed(self, mode):
        self.engine_pages.setCurrentIndex(int(mode == "llm"))
        self.shared_layouts[mode].insertWidget(0, self.shared_fields)
        self.persist_timer.start()

    def threshold(self, box, title, key, default):
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(round(default * 100))
        value = self.add_control(key, number(0, 1, default, 2))
        value.setSingleStep(.01)
        value.setFixedWidth(69)
        slider.valueChanged.connect(lambda amount: value.setValue(amount / 100))
        value.valueChanged.connect(lambda amount: slider.setValue(round(amount * 100)))
        box.addWidget(label(title, "muted"))
        box.addLayout(row(slider, value))

    def build_wd(self):
        widget = QWidget()
        box = layout(widget, spacing=7)
        self.wd_model = labelled(box, "模型", combo(MODEL_LABELS))
        self.wd_model.currentIndexChanged.connect(lambda *_: self.persist_timer.start())
        self.wd_model.setObjectName("wd14Model")
        self.model_id = label(self.wd_model.currentData(), "muted")
        self.model_id.setFont(mono(11))
        box.addWidget(self.model_id)
        self.model_access = label("", "muted")
        self.model_access.setWordWrap(True)
        self.model_access.setTextFormat(Qt.TextFormat.RichText)
        self.model_access.setOpenExternalLinks(True)
        box.addWidget(self.model_access)
        box.addWidget(self.add_control("use_model_thresholds", check("使用模型推荐阈值", True)))
        self.manual_thresholds = QWidget()
        thresholds = layout(self.manual_thresholds, spacing=7)
        self.threshold(thresholds, "通用标签阈值", "threshold", .35)
        self.threshold(thresholds, "角色标签阈值", "character_threshold", .60)
        box.addWidget(self.manual_thresholds)
        shared = QWidget()
        self.shared_layouts = {"wd": layout(shared, spacing=6)}
        self.shared_fields = self.build_shared()
        self.shared_layouts["wd"].addWidget(self.shared_fields)
        box.addWidget(shared)
        box.addWidget(rule())
        extras = QWidget()
        options = layout(extras, spacing=5)
        self.add_option(options, "附加提示词", "additional_tags", field("附加到推理输出"))
        self.add_option(options, "排除标签", "exclude_tags", field("逗号分隔"))
        for title, key, default in (("下划线转空格", "replace_underscore", True),
                                    ("转义括号", "escape_tag", False),
                                    ("按字母排序", "sort_by_alphabetical_order", False),
                                    ("置信度转权重", "add_confident_as_weight", False)):
            options.addWidget(self.add_control(key, check(title, default)))
        self.add_option(options, "下划线豁免词", "replace_underscore_excludes", field(value="0_0, (o)_(o), ^_^, o_o"))
        box.addWidget(Disclosure("标签格式与排除", extras, opened=True))
        advanced = QWidget()
        advanced_box = layout(advanced, spacing=5)
        self.add_option(advanced_box, "自定义模型目录", "model_dir", field("留空使用应用默认模型目录"))
        self.add_option(advanced_box, "HF 镜像地址", "hf_endpoint", field("https://hf-mirror.com"))
        box.addWidget(Disclosure("模型目录与下载镜像", advanced))
        box.addStretch()
        return widget

    def update_model_tooltip(self, *_):
        model_id = self.wd_model.currentData()
        model = tagger_engine.LOCAL_MODELS[model_id]
        self.wd_model.setToolTip(model.repo)
        self.model_id.setText(model_id)
        self.model_access.setVisible(model.gated)
        if model.gated:
            self.model_access.setText(f'首次下载需在 <a href="https://huggingface.co/{model.repo}">模型页面</a>'
                                      '同意使用条款，并用 hf auth login 登录或设置 HF_TOKEN。')
        recommended = self.controls["use_model_thresholds"]
        recommended.setVisible(bool(model.thresholds))
        self.manual_thresholds.setVisible(not (model.thresholds and recommended.isChecked()))

    def add_option(self, box, title, key, widget):
        return labelled(box, title, self.add_control(key, widget))

    def build_shared(self):
        widget = QWidget()
        box = layout(widget, spacing=5)
        box.addWidget(rule())
        self.add_option(box, "自定义前缀 / 触发词", "prefix_tags", field("逗号分隔，如 character_v2"))
        box.addWidget(self.add_control("lock_prefix_order", check("锁定前缀顺序", True)))
        self.add_option(box, "TXT 冲突策略", "conflict_mode", combo(CONFLICTS))
        box.addLayout(row(self.add_control("remove_duplicates", check("去重", True)),
                          self.add_control("create_backup", check("覆盖前备份")), None, spacing=14))
        self.controls["create_backup"].setToolTip("将原 TXT 备份到 .caption_backups")
        return widget

    def build_llm(self):
        widget = QWidget()
        box = layout(widget, spacing=7)
        self.provider = labelled(box, "提供商", combo([("llm-openai · OpenAI 兼容", "llm-openai"),
                                                        ("llm-claude · Claude 兼容", "llm-claude"),
                                                        ("llm-custom · 自定义协议", "llm-custom")]))
        self.provider.currentIndexChanged.connect(self.provider_changed)
        self.add_option(box, "API Base URL", "api_base", field("如 http://127.0.0.1:11434/v1"))
        box.addWidget(label("API Key", "muted"))
        key = self.add_control("api_key", field("API 密钥"))
        key.setEchoMode(QLineEdit.EchoMode.Password)
        eye = button(glyph="eye", action=lambda: key.setEchoMode(QLineEdit.EchoMode.Normal if
                     key.echoMode() == QLineEdit.EchoMode.Password else QLineEdit.EchoMode.Password), tool=True)
        eye.setToolTip("显示 / 隐藏 API Key")
        box.addLayout(row(key, eye))
        model = combo([])
        model.setEditable(True)
        model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        model.setMinimumContentsLength(12)
        model.lineEdit().setPlaceholderText("刷新获取，或手动输入模型名称")
        self.llm_model = self.add_option(box, "模型名称", "llm_model", model)
        self.reasoning_effort = combo([("服务默认", "")])
        self.reasoning_effort.setAccessibleName("思维强度")
        self.refresh_models = button(glyph="refresh", action=self.discover_models, tool=True)
        self.refresh_models.setToolTip("刷新模型与思维强度")
        self.refresh_models.setAccessibleName("刷新模型与思维强度")
        box.addWidget(label("思维强度", "muted"))
        box.addLayout(row(self.reasoning_effort, self.refresh_models))
        self.llm_discovery_note = label("", "muted")
        self.llm_discovery_note.setWordWrap(True)
        box.addWidget(self.llm_discovery_note)
        custom = QWidget()
        custom_box = layout(custom, spacing=5)
        self.add_option(custom_box, "协议类型", "api_style",
                        combo([("OpenAI compatible", "openai-compatible"), ("Claude compatible", "claude-compatible")]))
        self.add_option(custom_box, "API 路径", "api_path", field("留空使用协议默认路径"))
        box.addWidget(custom)
        self.custom = custom
        self.provider_changed()
        box.addWidget(rule())
        self.add_option(box, "模板预设", "template_preset", combo(TEMPLATES))
        self.controls["template_preset"].currentIndexChanged.connect(self.template_changed)
        self.add_option(box, "输出模式", "output_mode", combo([("auto · 按模板", "auto"), ("tags · 标签", "tags"),
                                                                ("raw_text · 原文", "raw_text")]))
        grid = QGridLayout()
        grid.setSpacing(5)
        for i, (title, key, spin) in enumerate((
                ("Temperature", "temperature", number(0, 2, .2, 2)), ("Max Tokens", "max_tokens", number(1, 32768, 300)),
                ("Timeout · 秒", "timeout", number(1, 900, 120)), ("图片最大边长", "max_image_side", number(32, 8192, 1536)))):
            part = QWidget()
            self.add_option(layout(part, spacing=4), title, key, spin)
            grid.addWidget(part, i // 2, i % 2)
        box.addLayout(grid)
        prompts = QWidget()
        prompt_box = layout(prompts, spacing=5)
        self.add_option(prompt_box, "System Prompt", "system_prompt", plain(height=66))
        self.add_option(prompt_box, "User Template", "user_template", plain(height=77))
        hint = label("{filename}  {stem}\n{relative_path}  {existing_caption}", "muted")
        hint.setFont(mono(11))
        hint.setWordWrap(True)
        prompt_box.addWidget(hint)
        box.addWidget(Disclosure("编辑 System Prompt 与 User Template", prompts))
        shared = QWidget()
        self.shared_layouts["llm"] = layout(shared, spacing=6)
        box.addWidget(shared)
        box.addStretch()
        return widget

    def provider_changed(self, *_):
        provider = self.provider.currentData()
        self.custom.setVisible(provider == "llm-custom")
        default_url = tagger_engine.LLM_MODELS[provider]
        self.controls["api_base"].setPlaceholderText(default_url + "  /  Ollama / 中转" if default_url
                                                    else "例如 http://127.0.0.1:11434/v1")
        self.persist_timer.start()

    def connect_discovery_controls(self):
        self.provider.currentIndexChanged.connect(self.invalidate_model_catalog)
        self.controls["api_style"].currentIndexChanged.connect(self.invalidate_model_catalog)
        for name in ("api_base", "api_key", "api_path"):
            self.controls[name].textChanged.connect(self.invalidate_model_catalog)
        self.llm_model.currentTextChanged.connect(self.update_reasoning_options)
        self.reasoning_effort.currentIndexChanged.connect(self.save_effort_choice)
        self.update_reasoning_options()

    def llm_connection(self):
        provider = self.provider.currentData()
        return tagger_engine.TaggerConfig(model_id=provider, api_base=self.controls["api_base"].text().strip(),
                                          api_key=self.controls["api_key"].text().strip(),
                                          api_style=self.controls["api_style"].currentData(),
                                          api_path=self.controls["api_path"].text() if provider == "llm-custom" else "",
                                          timeout=self.controls["timeout"].value())

    def invalidate_model_catalog(self, *_):
        self.catalog_revision += 1
        self.catalog_status = ""
        self.llm_catalog.clear()
        self.effort_preferences.clear()
        self.populate_models()

    def populate_models(self):
        current = self.llm_model.currentText().strip() or next(iter(self.llm_catalog), "")
        with QSignalBlocker(self.llm_model):
            self.llm_model.clear()
            self.llm_model.addItems(list(self.llm_catalog))
            self.llm_model.setCurrentIndex(self.llm_model.findText(current))
            self.llm_model.setEditText(current)
        self.update_reasoning_options()

    def discover_models(self):
        config = self.llm_connection()
        if not tagger_engine.llm_discovery_available(config):
            return
        self.catalog_revision += 1
        revision = self.catalog_revision
        self.catalog_status = "loading"
        self.update_reasoning_options()

        def receive(models, error):
            if revision != self.catalog_revision or self.studio.closing:
                return
            self.catalog_status = str(error) if error else "ready"
            if error is None:
                self.llm_catalog = models
                self.populate_models()
                self.persist_timer.start()
            else:
                self.update_reasoning_options()

        self.studio.jobs.run(lambda progress: tagger_engine.list_llm_models(config), receive)

    def update_reasoning_options(self, *_):
        connected = tagger_engine.llm_discovery_available(self.llm_connection())
        loading = self.catalog_status == "loading"
        name = self.llm_model.currentText().strip()
        model = self.llm_catalog.get(name)
        levels = model.efforts if connected and model and not loading else ()
        with QSignalBlocker(self.reasoning_effort):
            self.reasoning_effort.clear()
            self.reasoning_effort.addItem("服务默认", "")
            for level in levels:
                self.reasoning_effort.addItem(level, level)
            select(self.reasoning_effort, self.effort_preferences.get(name, ""))
        self.reasoning_effort.setEnabled(bool(levels))
        self.refresh_models.setEnabled(connected and not loading)
        if not connected:
            note = "填写 API 地址或密钥后可刷新。"
        elif loading:
            note = "正在读取模型和可用档位…"
        elif self.catalog_status == "ready":
            if levels:
                note = f"已读取 {len(self.llm_catalog)} 个模型。"
            elif self.llm_catalog:
                note = "当前模型无可用的思维档位，使用服务默认值。"
            else:
                note = "接口未返回可选模型，可以手动输入名称。"
        elif self.catalog_status:
            note = self.catalog_status
        else:
            note = "点击刷新读取模型和可用档位。"
        self.llm_discovery_note.setText(note)

    def save_effort_choice(self):
        self.effort_preferences[self.llm_model.currentText().strip()] = self.reasoning_effort.currentData() or ""
        self.persist_timer.start()

    def template_changed(self, *_):
        preset = tagger_engine.LLM_TEMPLATE_PRESETS[self.controls["template_preset"].currentData()]
        for key in ("system_prompt", "user_template"):
            self.controls[key].setPlaceholderText(preset[key])

    def build_execution(self):
        widget = panel()
        box = layout(widget, margin=9, spacing=6)
        self.scope = combo(SCOPES)
        self.scope.currentIndexChanged.connect(self.update_actions)
        self.progress_text = label("就绪", "muted")
        self.trial = button("单张试跑（预览）", lambda: self.run_batch(True), glyph="play")
        self.run_button = button("开始批量打标", self.run_batch, glyph="play", role="primary")
        self.cancel = button("取消", self.cancel_batch)
        box.addLayout(row(label("执行范围", "muted"), self.scope, self.progress_text, None, self.trial, self.run_button, self.cancel))
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        box.addWidget(self.progress)
        self.log = plain("批量任务运行时会在这里显示逐张结果", 93)
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(500)
        content = QWidget()
        log_box = layout(content, spacing=4)
        self.download_controls = QWidget()
        self.pause_download = button("暂停下载", self.toggle_download_pause)
        self.discard_download = button("删除未完成下载", self.remove_partial_download, glyph="trash")
        self.discard_download.setToolTip("结束任务并清除未完成的模型下载")
        layout(self.download_controls).addLayout(row(None, self.pause_download, self.discard_download))
        self.download_controls.hide()
        log_box.addWidget(self.download_controls)
        log_box.addWidget(self.log)
        self.log_panel = Disclosure("执行日志", content)
        box.addWidget(self.log_panel)
        return widget

    def restore_config(self):
        config = self.studio.settings.tagger_config
        self.wd_identifier = config.get("wd_model_id", MODEL_LABELS[0][1])
        current = config.get("model_id", self.wd_identifier)
        select(self.wd_model, current if current in tagger_engine.LOCAL_MODELS else self.wd_identifier)
        llm = dict(self.studio.settings.llm_profiles) if isinstance(self.studio.settings.llm_profiles, dict) else {}
        if current in tagger_engine.LLM_MODELS:
            select(self.provider, current)
        else:
            select(self.provider, config.get("llm_provider", llm.get("provider", "llm-openai")))
        defaults = asdict(tagger_engine.TaggerConfig(template_preset="natural-caption"))
        defaults.update(hf_endpoint=self.studio.settings.hf_endpoint)
        for key, widget in self.controls.items():
            value = config.get(key, llm.get(key, defaults.get(key)))
            try:
                if isinstance(widget, QCheckBox):
                    widget.setChecked(bool(value))
                elif isinstance(widget, QPlainTextEdit):
                    widget.setPlainText(str(value or ""))
                elif isinstance(widget, QLineEdit):
                    widget.setText(str(value or ""))
                elif isinstance(widget, QComboBox) and widget.isEditable():
                    widget.setEditText(str(value or ""))
                elif hasattr(widget, "currentData"):
                    select(widget, value)
                else:
                    widget.setValue(value)
            except (ValueError, TypeError, OverflowError):
                continue
        self.template_changed()
        self.engine.set_value("llm" if current in tagger_engine.LLM_MODELS else "wd")
        self.global_hf = self.studio.settings.hf_endpoint
        self.global_model = config.get("model_dir", "") or ""
        self.effort_preferences[self.llm_model.currentText().strip()] = config.get("reasoning_effort", "")
        self.persist_timer.stop()

    def sync_global_fields(self):
        hf = self.studio.settings.hf_endpoint
        model_dir = self.studio.settings.tagger_config.get("model_dir", "") or ""
        if hf != self.global_hf:
            self.global_hf = hf
            self.controls["hf_endpoint"].setText(hf)
        if model_dir != self.global_model:
            self.global_model = model_dir
            self.controls["model_dir"].setText(model_dir)

    def config(self):
        values = {}
        for key, widget in self.controls.items():
            if isinstance(widget, QCheckBox):
                value = widget.isChecked()
            elif isinstance(widget, QPlainTextEdit):
                value = widget.toPlainText()
            elif isinstance(widget, QLineEdit):
                value = widget.text()
            elif isinstance(widget, QComboBox) and widget.isEditable():
                value = widget.currentText()
            elif hasattr(widget, "currentData"):
                value = widget.currentData()
            else:
                value = widget.value()
            values[key] = value
        llm = self.engine.value() == "llm"
        values["model_id"] = self.provider.currentData() if llm else self.wd_model.currentData()
        if llm:
            values["api_base"] = values["api_base"].strip()
            values["llm_model"] = values["llm_model"].strip()
            choice = self.llm_catalog.get(values["llm_model"])
            values["reasoning_effort"] = self.reasoning_effort.currentData() or ""
            values["adaptive_thinking"] = bool(choice and choice.adaptive and values["reasoning_effort"])
        return tagger_engine.TaggerConfig(**values)

    def persist(self):
        self.persist_timer.stop()
        settings = self.studio.settings
        provider = self.provider.currentData()
        settings.tagger_config = {**asdict(self.config()), "wd_model_id": self.wd_model.currentData(),
                                  "llm_provider": provider,
                                  "reasoning_effort": self.effort_preferences.get(self.llm_model.currentText().strip(), "")}
        if isinstance(settings.llm_profiles, dict):
            settings.llm_profiles = {**settings.llm_profiles, "provider": provider}
        settings.hf_endpoint = self.controls["hf_endpoint"].text().strip()
        self.global_hf = settings.hf_endpoint
        self.global_model = settings.tagger_config.get("model_dir", "") or ""
        self.studio.save_settings()

    def refresh_folders(self):
        with QSignalBlocker(self.folders):
            self.folders.clear()
            self.folders.addItem("选择图库文件夹", None)
            for item in self.studio.folders:
                self.folders.addItem(item.path.name, str(item.path))
                self.folders.setItemData(self.folders.count() - 1, str(item.path), Qt.ItemDataRole.ToolTipRole)
            index = self.folders.findData(str(self.folder)) if self.folder else 0
            if self.folder and index < 0:
                self.folders.addItem(self.folder.name, str(self.folder))
                self.folders.setItemData(self.folders.count() - 1, str(self.folder), Qt.ItemDataRole.ToolTipRole)
                index = self.folders.count() - 1
            self.folders.setCurrentIndex(max(0, index))

    def choose_folder(self):
        picked = choose_directory(self, "选择数据集目录", self.folder or Path.home())
        if picked:
            self.open_folder(picked)

    def folder_selected(self, *_):
        if path := self.folders.currentData():
            self.open_folder(path)

    def open_folder(self, path, wanted=None):
        if self.busy:
            return
        path = Path(path).absolute()
        self.wanted = Path(wanted) if wanted else None
        if wanted:
            self.studio.clear_search()
            self.contains.clear()
            self.exclude.clear()
            self.name_search.clear()
            self.txt_status.setCurrentIndex(0)
        if self.folder != path:
            self.path = None
        self.folder = path
        self.refresh_folders()
        self.reload()

    def reload(self):
        if not self.folder or self.busy:
            return
        folder, recursive = self.folder, self.recursive.isChecked()
        self.revision += 1
        revision = self.revision
        self.loading = True
        self.update_actions()

        def load(progress):
            if recursive:
                library = scan([folder])
                photos = [p for p in library.images if p.is_image]
            else:
                photos = []
                for path in folder.iterdir():
                    if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
                        info = path.stat()
                        photos.append(Photo(path, info.st_mtime_ns, info.st_size))
            photos.sort(key=lambda item: (name_order(item.path.name), str(item.path).casefold()))
            _, originals, errors = read_captions(photos)
            return photos, originals, errors

        def done(result, error):
            if revision != self.revision:
                return
            self.loading = False
            if error:
                self.photos = []
                self.apply_filter()
                return error_dialog(self, "无法读取数据集", error)
            self.photos, originals, self.unreadable = result
            self.originals.update({path: value for path, value in originals.items() if path not in self.drafts})
            if self.unreadable:
                self.studio.notify(f"{len(self.unreadable)} 个 TXT 无法读取", "danger")
            self.refresh_counts()
            self.apply_filter()
            self.studio.refresh_header()

        self.studio.jobs.run(load, done)

    def sidecar(self):
        return self.path.with_suffix(".txt") if self.path else None

    def text(self, sidecar):
        if sidecar in self.drafts:
            return self.drafts[sidecar]
        return (self.originals.get(sidecar) or b"").decode("utf-8-sig")

    def schedule_filter(self, *_):
        self.filter_timer.start()

    def set_search(self, text):
        self.name_search.setText(text)

    def choose_frequency(self, item, *, allow_range=True):
        self.choose_tag("frequency", self.folder, self.frequency_tags, self.frequencies.row(item), allow_range=allow_range)

    def choose_tag(self, source, path, tags, index, *, allow_range=True):
        tag = tags[index]
        anchor = self.tag_anchors.get(source)
        shift = allow_range and bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        if shift and anchor and anchor[0] == path and anchor[1] in tags:
            _, origin, first = anchor
            if first >= len(tags) or tags[first] != origin:
                first = tags.index(origin)
            start, finish = sorted((first, index))
            selected = tags[start:finish + 1]
        else:
            self.tag_anchors[source] = (path, tag, index)
            selected = [tag]
        self.contains.setText(", ".join(dict.fromkeys(selected)))

    def update_tag_selection(self, *_):
        selected = {value.casefold() for value in split_tags(self.contains.text())}
        for tag, item in self.filter_tag_buttons:
            checked = tag.casefold() in selected
            if item.property("filterSelected") != checked:
                item.setProperty("filterSelected", checked)
                repolish(item)
        selection = QItemSelection()
        for tag in selected:
            for item in self.frequency_items.get(tag, ()):
                index = self.frequencies.indexFromItem(item)
                selection.select(index, index)
        self.frequencies.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def apply_filter(self):
        required = {tag.casefold() for tag in split_tags(self.contains.text())}
        excluded = {tag.casefold() for tag in split_tags(self.exclude.text())}
        word = self.name_search.text().strip().casefold()
        status = self.txt_status.currentData()
        filtered = []
        entries = []
        for photo in self.photos:
            path = photo.path
            sidecar = path.with_suffix(".txt")
            dirty = sidecar in self.drafts
            has_txt = self.originals.get(sidecar) is not None or sidecar in self.unreadable
            tags = split_tags(self.text(sidecar))
            keys = {tag.casefold() for tag in tags}
            if (word not in path.name.casefold() or bool(excluded & keys) or
                (required and not (required <= keys if self.combine.value() == "and" else required & keys)) or
                (status == "has" and not has_txt) or (status == "missing" and has_txt) or (status == "dirty" and not dirty)):
                continue
            filtered.append(path)
            detail = f"{len(tags)} 个标签"
            if self.recursive.isChecked() and path.parent != self.folder:
                detail += f"  ·  {path.parent.name}"
            entries.append(Entry(path, path.name, detail, stamp=photo.modified,
                                 dot="warning" if dirty else "success" if has_txt else "muted"))
        self.filtered = filtered
        self.refreshing = True
        self.cards.set_entries(entries, preserve=True)
        desired, self.wanted = self.wanted or self.path, None
        if not self.cards.focus_path(desired) and entries:
            self.cards.setCurrentIndex(self.cards.data_model.index(0))
        self.refreshing = False
        self.current_changed()
        self.dataset_count.setText(f"{len(filtered)} / {len(self.photos)} 张")
        self.update_actions()
        self.studio.refresh_header()

    def current_changed(self, *_):
        if self.refreshing:
            return
        item = self.cards.current_entry()
        previous, self.path = self.path, item.path if item else None
        self.preview.set_path(self.path)
        self.preview.set_navigation(self.cards.currentIndex().row(), len(self.filtered))
        if self.image_viewer is not None:
            if self.path is None:
                self.image_viewer.close()
            else:
                self.image_viewer.set_images(self.filtered, self.path)
        filename = self.path.name if self.path else "图片预览"
        self.file_title.setText(self.file_title.fontMetrics().elidedText(filename, Qt.TextElideMode.ElideMiddle, 240))
        self.file_title.setToolTip(str(self.path or ""))
        if self.path:
            record = self.studio.index.get_record(self.path) or {}
            dims = f"{record['width']} × {record['height']}" if record.get("width") else self.path.suffix.lstrip(".").upper()
        else:
            dims = "未选择"
        self.file_meta.setText(dims)
        self.gif.setVisible(bool(self.path and self.path.suffix.lower() == ".gif"))
        sidecar = self.sidecar()
        if previous != self.path or self.raw.toPlainText() != self.text(sidecar):
            with QSignalBlocker(self.raw):
                self.raw.setPlainText(self.text(sidecar))
        self.update_chips()
        self.update_actions()

    def toggle_zoom(self):
        self.preview.fit_view(not self.preview.fit)

    def step_photo(self, direction):
        index = self.cards.currentIndex()
        target = index.row() + direction
        if index.isValid() and 0 <= target < len(self.filtered):
            self.cards.focus_path(self.filtered[target])

    def open_image_viewer(self, *_):
        if self.loading or self.path is None:
            return
        if self.image_viewer is None:
            self.image_viewer = ImageViewer(self.studio, annotate=True)
            self.image_viewer.image_changed.connect(self.cards.focus_path)
            self.image_viewer.finished.connect(self.viewer_closed)
        self.image_viewer.set_images(self.filtered, self.path)
        self.image_viewer.show()
        self.image_viewer.raise_()
        self.image_viewer.activateWindow()

    def viewer_closed(self, _):
        self.image_viewer = None

    def update_actions(self, *_):
        editable = self.path is not None and not self.busy and not self.loading and self.sidecar() not in self.unreadable
        self.enlarge.setEnabled(self.path is not None and not self.loading)
        for item in (self.raw, self.new_tag, self.add_tag_button):
            item.setEnabled(editable)
        dirty = self.sidecar() in self.drafts
        self.save_current.setEnabled(editable and dirty)
        self.revert.setEnabled(editable and dirty)
        self.save_all.setEnabled(bool(self.drafts) and not self.busy and not self.loading)
        self.apply_cleanup.setEnabled(not self.busy and not self.loading and bool(self.filtered))
        self.trial.setEnabled(editable)
        self.run_button.setEnabled(bool(self.targets(self.scope.currentData())) and not self.busy and not self.loading)
        self.cancel.setEnabled(self.busy and self.cancel_event is not None and not self.cancel_event.is_set())
        if self.download_active:
            self.pause_download.setEnabled(self.cancel.isEnabled())
            self.discard_download.setEnabled(self.cancel.isEnabled())
        self.folders.setEnabled(not self.busy)
        self.recursive.setEnabled(not self.busy)
        self.draft_status.setText(f"{len(self.drafts)} 个未保存" if self.drafts else "已同步")

    def stage_text(self, sidecar, text):
        if sidecar not in self.unreadable:
            old = (self.originals.get(sidecar) or b"").decode("utf-8-sig")
            if text == old:
                self.drafts.pop(sidecar, None)
            else:
                self.drafts[sidecar] = text

    def raw_changed(self):
        if self.path and not self.busy:
            self.stage_text(self.sidecar(), self.raw.toPlainText())
            self.update_chips()
            self.stats_timer.start()
            # Preserve the active text cursor while editing with a filter applied.
            self.update_list_rows()
            self.update_actions()

    def update_list_rows(self):
        for index, entry in enumerate(self.cards.data_model.entries):
            sidecar = entry.path.with_suffix(".txt")
            dirty = sidecar in self.drafts
            detail = f"{len(split_tags(self.text(sidecar)))} 个标签"
            if self.recursive.isChecked() and entry.path.parent != self.folder:
                detail += f"  ·  {entry.path.parent.name}"
            entry.subtitle = detail
            entry.dot = "warning" if dirty else "success" if self.originals.get(sidecar) is not None else "muted"
        self.cards.viewport().update()

    def update_chips(self):
        self.filter_tag_buttons.clear()
        while self.chips.count():
            item = self.chips.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        tags = split_tags(self.text(self.sidecar()))
        for index, tag in enumerate(tags):
            chip = QFrame()
            chip.setProperty("tagChip", True)
            chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            box = layout(chip, False, spacing=1)
            box.setContentsMargins(4, 1, 3, 1)
            item = button(tag, lambda checked=False, i=index: self.choose_tag("chips", self.path, tags, i), role="tagText")
            self.filter_tag_buttons.append((tag, item))
            item.setToolTip(tag + "\nShift + 点击选择范围\n右键可置顶")
            item.setText(item.fontMetrics().elidedText(tag, Qt.TextElideMode.ElideRight,
                                                     max(16, self.chip_scroll.viewport().width() // 4 - 36)))
            item.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            item.customContextMenuRequested.connect(lambda point, item=item, i=index: self.chip_menu(item, point, i))
            remove = button("×", lambda checked=False, i=index: self.edit_tag(i), tool=True, role="tagRemove")
            remove.setToolTip("删除标签")
            remove.setAccessibleName(f"删除标签 {tag}")
            remove.setEnabled(not self.busy)
            remove.setFixedSize(20, 21)
            box.addWidget(item)
            box.addWidget(remove)
            self.chips.addWidget(chip, index // 4, index % 4, Qt.AlignmentFlag.AlignLeft)
        if not tags:
            self.chips.addWidget(label("此图片暂无标签", "muted"), 0, 0)
        self.update_tag_selection()

    def chip_menu(self, item, point, index):
        menu = QMenu(item)
        menu.addAction("移到首位", lambda: self.edit_tag(index, True))
        menu.addAction("删除标签", lambda: self.edit_tag(index))
        if not self.busy:
            menu.exec(item.mapToGlobal(point))

    def edit_tag(self, index, move=False):
        if self.busy or self.sidecar() in self.unreadable:
            return
        tags = list(split_tags(self.text(self.sidecar())))
        tag = tags.pop(index)
        if move:
            tags.insert(0, tag)
        self.raw.setPlainText(", ".join(tags))

    def add_tag(self):
        if not self.path or self.busy:
            return
        new = split_tags(self.new_tag.text())
        if new:
            text = self.text(self.sidecar()).strip()
            self.raw.setPlainText(", ".join(filter(None, (text, *new))))
            self.new_tag.clear()

    def revert_current(self):
        self.drafts.pop(self.sidecar(), None)
        self.refresh_counts()
        self.apply_filter()

    def save(self, all_drafts=True):
        if self.busy or self.loading:
            return
        paths = list(self.drafts) if all_drafts else [self.sidecar()]
        changes = {path: (self.originals.get(path), (self.drafts[path],)) for path in paths if path in self.drafts}
        if not changes:
            return
        self.busy = True
        self.update_actions()

        def done(result, error):
            self.busy = False
            if error:
                self.update_actions()
                return error_dialog(self, "无法保存 TXT", error)
            saved, errors = result
            self.originals.update(saved)
            if saved:
                for path in saved:
                    self.drafts.pop(path, None)
                self.studio.captions_changed()
                self.studio.notify(f"已保存 {len(saved)} 个 TXT", "success")
            if errors:
                error_dialog(self, "有 TXT 未保存", "\n".join(f"{path.name} · {message}" for path, message in errors.items()))
            self.refresh_counts()
            self.apply_filter()

        self.studio.jobs.run(lambda progress: write_captions(changes), done)

    def refresh_counts(self):
        sides = {photo.path.with_suffix(".txt") for photo in self.photos}
        self.counts = Counter(tag for path in sides for tag in set(split_tags(self.text(path))))
        self.refresh_stats()

    def refresh_stats(self, *_):
        query = self.freq_search.text().strip().casefold()
        order = self.freq_order.currentText()
        tags = sorted_tags((tag for tag in self.counts if query in tag.casefold()), self.counts, order)
        self.frequencies.clear()
        self.frequency_items.clear()
        self.frequency_tags = tags
        for tag in tags:
            item = QListWidgetItem(f"{tag} - {self.counts[tag]}")
            item.setData(Qt.ItemDataRole.UserRole, tag)
            item.setToolTip(item.text() + "\nShift + 点击选择范围")
            self.frequency_items.setdefault(tag.casefold(), []).append(item)
            self.frequencies.addItem(item)
        self.update_tag_selection()

    def frequency_menu(self, point):
        item = self.frequencies.itemAt(point)
        if not item:
            return
        tag = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        menu.addAction("筛选含此标签的图片", lambda: self.choose_frequency(item, allow_range=False))
        menu.addAction("加入排除标签", lambda: self.exclude.setText(", ".join(dict.fromkeys([*split_tags(self.exclude.text()), tag]))))
        menu.addAction("从清洗范围批量删除", lambda: self.delete_tag_batch(tag))
        menu.exec(self.frequencies.viewport().mapToGlobal(point))

    def delete_tag_batch(self, tag):
        select(self.cleanup_op, "replace")
        self.cleanup_input.setText(tag)
        self.cleanup_replacement.clear()
        self.cleanup()

    def cleanup(self):
        if self.busy:
            return
        targets = self.targets(self.cleanup_range.currentData())
        operation = self.cleanup_op.currentData()
        old = split_tags(self.cleanup_input.text())
        replacement = split_tags(self.cleanup_replacement.text())
        acc = {item.casefold() for item in old}
        updated = 0
        for sidecar in dict.fromkeys(path.with_suffix(".txt") for path in targets):
            if sidecar in self.unreadable:
                continue
            original = self.text(sidecar)
            tags = list(split_tags(original))
            if operation == "prefix":
                tags = [*old, *([tag for tag in tags if tag.casefold() not in acc] if self.cleanup_lock.isChecked() else tags)]
            elif operation == "suffix":
                tags.extend(old)
            elif operation == "replace":
                tags = [word for tag in tags for word in (replacement if tag.casefold() in acc else (tag,))]
            elif operation == "dedupe":
                tags = list(dict.fromkeys(tags))
            elif operation in ("spaces", "underscores"):
                old_char, new_char = ("_", " ") if operation == "spaces" else (" ", "_")
                tags = [tag.replace(old_char, new_char) for tag in tags]
            elif operation in ("frequency", "alphabetical"):
                tags = sorted_tags(tags, self.counts, TAG_ORDERS[0 if operation == "frequency" else 2])
            updated_text = ", ".join(tags)
            if updated_text != original:
                self.stage_text(sidecar, updated_text)
                updated += 1
        self.refresh_counts()
        self.apply_filter()
        self.studio.notify(f"批量清洗已更新 {updated} 个草稿")

    def targets(self, scope):
        if scope == "current":
            return [self.path] if self.path else []
        if scope == "selected":
            return self.cards.selected_paths()
        return self.filtered[:]

    def cancel_batch(self):
        if self.cancel_event:
            self.cancel_event.set()
            self.progress_text.setText("正在取消…")
            self.update_actions()

    def toggle_download_pause(self):
        if self.download_active and self.model_download is not None:
            self.model_download.toggle_pause()
            paused = self.model_download.pause_requested.is_set()
            self.pause_download.setText("继续下载" if paused else "暂停下载")
            self.progress_text.setText("正在暂停下载…" if paused else "正在继续下载…")

    def remove_partial_download(self):
        if self.download_active and self.model_download is not None:
            self.model_download.discard()
            self.progress_text.setText("正在停止并清除未完成下载…")
            self.update_actions()

    def update_download(self, event, model_id, batch_total):
        if event.phase == "start":
            self.download_active = True
            self.download_file = None
            self.pause_download.setText("暂停下载")
            self.download_controls.show()
            self.update_actions()
            self.log_panel.toggle.setChecked(True)
            default = tagger_engine.model_folder(model_id).absolute()
            destination = event.folder.absolute()
            model = tagger_engine.LOCAL_MODELS[model_id]
            self.log.appendPlainText(f"未找到完整模型：{model_id}\n下载目录：{destination}")
            if destination != default:
                self.log.appendPlainText(f"默认目录：{default}")
            self.log.appendPlainText(f"手动下载可将 {model.filename} 与 selected_tags.csv 放入下载目录。"
                                     f"\n模型地址：https://huggingface.co/{model.repo}")
        elif event.phase == "end":
            self.download_active = False
            self.download_controls.hide()
            self.download_file = None
            self.progress.setRange(0, batch_total)
            self.progress.setValue(0)
            if self.cancel_event is not None and not self.cancel_event.is_set():
                self.progress_text.setText("正在载入模型…")
        elif event.phase == "connecting":
            self.download_file = None
            self.progress.setRange(0, 0)
            self.progress_text.setText("正在连接下载服务器…")
        elif event.phase == "paused":
            self.download_file = None
            self.log.appendPlainText(f"已暂停：{event.filename}")
            if self.progress.maximum() == 0:
                self.progress.setRange(0, 1)
                self.progress.setValue(0)
            self.progress_text.setText("已暂停下载")
        elif event.phase in ("transfer", "file_done"):
            fraction = event.received / event.total if event.total else 0
            size = f"{event.received / 1048576:.2f} / {event.total / 1048576:.2f} MiB"
            status = "下载完成" if event.phase == "file_done" else f"{fraction:.1%}"
            line = f"{event.filename}  ·  {size}  ·  {status}"
            if self.download_file != event.filename:
                self.log.appendPlainText(line)
                self.download_file = event.filename
            else:
                cursor = self.log.textCursor()
                cursor.movePosition(QTextCursor.MoveOperation.End)
                cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
                cursor.insertText(line)
                self.log.setTextCursor(cursor)
            self.progress.setRange(0, 1000)
            self.progress.setValue(round(fraction * 1000))
            if self.model_download is not None and not self.model_download.cancelled.is_set() and not self.model_download.pause_requested.is_set():
                self.progress_text.setText(f"正在下载模型  {fraction:.1%}")
        else:
            message = {"cancelled": "下载已停止。下次运行可继续下载。",
                       "discarded": "已删除未完成的下载。"}
            self.log.appendPlainText(message[event.phase])

    def run_batch(self, trial=False):
        if self.busy or self.loading:
            return
        targets = self.targets("current" if trial else self.scope.currentData())
        if not targets:
            return
        if not trial and any(path.with_suffix(".txt") in self.drafts for path in targets):
            return error_dialog(self, "请先处理未保存草稿", "目标范围内还有未保存的 TXT。保存或撤销这些修改后再运行批量打标。")
        config = self.config()
        if config.model_id in tagger_engine.LLM_MODELS:
            config = replace(config, additional_tags="", exclude_tags="", replace_underscore=False,
                             escape_tag=False, sort_by_alphabetical_order=False, add_confident_as_weight=False,
                             api_path=config.api_path if config.model_id == "llm-custom" else "")
        self.persist()
        self.cancel_event = cancel = Event()
        download = ModelDownload(cancel, None) if config.model_id in tagger_engine.LOCAL_MODELS else None
        self.model_download = download
        self.busy = True
        self.last_result = None
        self.trial_caption = None
        self.progress.setRange(0, len(targets))
        self.progress.setValue(0)
        message = "正在准备本地模型，首次运行可能需要下载" if config.model_id in tagger_engine.LOCAL_MODELS else "正在启动"
        self.progress_text.setText(f"{message}  0 / {len(targets)}")
        self.log.clear()
        self.update_actions()
        trial_text = self.text(self.sidecar()) if trial else ""

        def work(progress):
            if download is not None:
                download.report = progress
            if trial:
                with TemporaryDirectory(prefix="image-manager-tagger-") as directory:
                    copy = Path(directory) / targets[0].name
                    shutil.copyfile(targets[0], copy)
                    if trial_text:
                        copy.with_suffix(".txt").write_text(trial_text, encoding="utf-8")
                    strategy = "overwrite" if config.conflict_mode == "ignore" else config.conflict_mode
                    return tagger_engine.batch_interrogate([copy], replace(config, create_backup=False, conflict_mode=strategy),
                                                           lambda *data: progress(data), cancel, download=download)
            return tagger_engine.batch_interrogate(targets, config, lambda *data: progress(data), cancel, download=download)

        def progress(data):
            if isinstance(data, DownloadProgress):
                self.update_download(data, config.model_id, len(targets))
                return
            count, total, item = data
            self.progress.setValue(count)
            if not cancel.is_set():
                self.progress_text.setText(f"处理中  {count} / {total}")
            status = {"processed": "已完成", "failed": "失败", "skipped": "已跳过"}[item.status]
            self.log.appendPlainText(f"{count}/{total}  {status}  {item.image_path.name}" +
                                     (f"  ·  {item.error}" if item.error else "") +
                                     (f"  ·  已备份至 {item.backup_path.parent.name}" if item.backup_path else ""))

        def done(result, error):
            self.busy = False
            self.cancel_event = None
            self.model_download = None
            self.last_result = result
            if error:
                self.progress_text.setText("打标失败")
                self.log.appendPlainText(str(error))
                error_dialog(self, "自动打标失败", error)
            else:
                verb = "已取消" if result.cancelled else "已完成"
                self.progress_text.setText(f"{verb} · 写入 {result.processed} / 跳过 {result.skipped} / 失败 {result.failed}"
                                           if not trial else f"试跑{verb} · {result.processed} / {result.total}")
                if trial and result.results:
                    self.trial_caption = result.results[0].caption
                    if self.trial_caption is not None:
                        self.log.appendPlainText("预览结果\n" + self.trial_caption)
                        self.show_trial(self.trial_caption)
                    elif result.results[0].error:
                        error_dialog(self, "试跑失败", result.results[0].error)
                if not trial and result.processed:
                    self.studio.captions_changed()
                    self.reload()
            self.update_actions()

        self.studio.jobs.run(work, done, progress)

    def show_trial(self, text):
        dialog = QDialog(self)
        dialog.setWindowTitle("单张打标预览")
        dialog.resize(600, 300)
        box = layout(dialog, margin=12)
        box.addWidget(label("推理结果", "heading"))
        editor = QPlainTextEdit(text)
        editor.setReadOnly(True)
        box.addWidget(editor, 1)
        box.addLayout(row(None, button("关闭", dialog.accept)))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        prepare_dialog(dialog).open()
