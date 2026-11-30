"""Shared metadata inspector and ComfyUI return workflow."""

import html
import json
import math
import re
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QGridLayout,
                               QLabel, QPlainTextEdit, QSizePolicy, QTextEdit, QWidget)

import comfy_client
from media import media_kind
from metadata import PARAM_NAMES, extract_summary, load_generation

from .dialogs import ask_text, exec_dialog
from .theme import colors, mono, update_icon
from .widgets import (button, card, choose_export, combo, error_dialog, label, layout,
                      row, rule, scroll, set_role)

PROMPT_MARKS = re.compile(r"(<lora\s*:[^<>]+>|\([^()]+:[+-]?(?:\d+(?:\.\d*)?|\.\d+)\))", re.I)


class LoraName(QLabel):
    def __init__(self, name):
        super().__init__(name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("role", "loraName")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(QColor(colors(self).accent_text))
        area = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, area.width())
        painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)


class InspectorPanel(QWidget):
    submitted = Signal(str)
    failed = Signal(str)

    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.path = None
        self.generation = None
        self.snapshot = {}
        self.request = 0
        self.sending = False
        self.checking = False
        self.current_url = None
        self.positive = self.negative = ""
        self.setMinimumWidth(325)
        self.setMaximumWidth(438)
        self.setProperty("panel", True)
        box = layout(self, margin=11, spacing=9)
        box.addWidget(label("图像检查器", "heading"))
        self.empty = label("选择一张图片查看生成参数", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(self.empty, 1)
        content = QWidget()
        self.scroller = scroll(content)
        body = layout(content, spacing=8)
        body.addWidget(self.build_info())
        body.addWidget(self.build_loras())
        body.addWidget(self.build_parameters())
        body.addWidget(self.build_caption())
        body.addStretch()
        box.addWidget(self.scroller, 1)
        self.comfy_card = self.build_comfy()
        box.addWidget(self.comfy_card)
        studio.annotations_changed.connect(self.on_annotations)
        studio.settings_changed.connect(self.refresh_address)
        studio.theme_changed.connect(self.recolor)
        self.set_path(None)

    def build_info(self):
        widget = card()
        box = layout(widget, margin=10, spacing=5)
        self.filename = label("", "heading")
        self.filename.setWordWrap(True)
        box.addWidget(self.filename)
        self.file_info = label("", "muted")
        self.file_info.setWordWrap(True)
        self.file_info.setFont(mono())
        box.addWidget(self.file_info)
        self.source = label("", "accent")
        box.addWidget(self.source)
        self.pick = button("保留", lambda: self.toggle_flag("pick"), glyph="check")
        self.reject = button("废片", lambda: self.toggle_flag("reject"), glyph="close")
        for item in (self.pick, self.reject):
            item.setCheckable(True)
        box.addLayout(row(self.pick, self.reject, None))
        return widget

    def build_loras(self):
        widget = card()
        box = layout(widget, margin=10, spacing=6)
        box.addWidget(label("LoRA", "heading"))
        content = QWidget()
        self.lora_box = layout(content, spacing=4)
        box.addWidget(content)
        return widget

    def build_parameters(self):
        widget = card()
        widget.setProperty("inspectorParameters", True)
        box = layout(widget, margin=10, spacing=5)
        self.stage = combo([])
        self.stage.currentIndexChanged.connect(self.show_stage)
        box.addLayout(row(label("生成参数", "heading"), None, button("复制参数", self.copy_parameters, glyph="copy")))
        box.addWidget(self.stage)
        self.parameters = QGridLayout()
        self.parameters.setHorizontalSpacing(10)
        self.parameters.setVerticalSpacing(4)
        box.addLayout(self.parameters)
        self.values = {}
        for i, title in enumerate(("模型", "采样器", "调度器", "步数", "CFG", "种子")):
            value = label("—")
            value.setFont(mono())
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.parameters.addWidget(label(title, "muted"), i, 0)
            self.parameters.addWidget(value, i, 1)
            self.values[title] = value
        self.parameters.setColumnStretch(1, 1)
        self.prompt_editors = {}
        for key, title in (("positive", "正向"), ("negative", "负向")):
            box.addLayout(row(label(title + " Prompt", "muted"), None,
                              button("复制" + title, lambda checked=False, key=key: self.copy(getattr(self, key)))))
            viewer = QTextEdit()
            viewer.setReadOnly(True)
            viewer.setFixedHeight(64 if key == "positive" else 47)
            self.prompt_editors[key] = viewer
            box.addWidget(viewer)
        box.addWidget(button("查看原始 JSON", self.show_raw))
        return widget

    def build_caption(self):
        widget = card()
        box = layout(widget, margin=10, spacing=6)
        box.addLayout(row(label("同名 TXT", "heading"), None,
                          button("打开打标站", lambda: self.studio.open_tagger(self.path), glyph="tag")))
        self.caption = QPlainTextEdit()
        self.caption.setReadOnly(True)
        self.caption.setFixedHeight(57)
        box.addWidget(self.caption)
        return widget

    def build_comfy(self):
        dock = QWidget()
        dock_box = layout(dock, spacing=6)
        dock_box.addWidget(rule())
        widget = card()
        widget.setProperty("comfyCard", True)
        dock_box.addWidget(widget)
        box = layout(widget, margin=8, spacing=5)
        self.connection = label("未检测", "muted")
        box.addLayout(row(label("ComfyUI 回流", "heading"), None, self.connection))
        self.address = button("", self.edit_address)
        self.address.setFont(mono(11))
        self.detect_button = button("检测连接", self.detect)
        address_row = row(self.address, self.detect_button, spacing=7)
        address_row.setStretch(0, 1)
        box.addLayout(address_row)
        self.randomize = QCheckBox("随机化 Seed")
        box.addLayout(row(self.randomize, None, button("导出 workflow.json", self.export, glyph="download")))
        self.send_button = button("在 ComfyUI 中打开工作流", self.send, glyph="send", role="primary")
        self.send_button.setToolTip("已装 studio_bridge 时直接加载到画布；未安装时自动复制工作流 JSON，到 ComfyUI 按 Ctrl+V 粘贴即可")
        box.addWidget(self.send_button)
        self.refresh_address()
        return dock

    def refresh_address(self):
        address = self.studio.settings.comfy_url
        if self.current_url == address:
            return
        self.current_url = address
        self.address.setText(self.address.fontMetrics().elidedText(address, Qt.TextElideMode.ElideMiddle, 188))
        self.address.setToolTip(address)
        self.set_connection("未检测", "muted")

    def set_connection(self, status, tone):
        self.connection.setText("●  " + status)
        set_role(self.connection, tone)

    def edit_address(self):
        current = self.studio.settings.comfy_url
        address, accepted = ask_text(self, "ComfyUI 地址", "服务地址", text=current)
        if accepted and address.strip():
            self.studio.settings.comfy_url = self.studio.url(address)
            self.studio.save_settings()

    def set_path(self, path):
        path = Path(path) if path else None
        same = self.path == path
        self.path = path
        self.empty.setVisible(path is None)
        self.scroller.setVisible(path is not None)
        self.comfy_card.setVisible(path is not None)
        if path is None:
            self.request += 1
            self.generation = None
            return
        self.snapshot = self.studio.index.get_record(path) or {}
        self.filename.setText(path.name)
        self.filename.setToolTip(str(path))
        self.show_info()
        if same:
            return
        self.scroller.verticalScrollBar().setValue(0)
        self.request += 1
        request = self.request
        self.generation = None
        self.show_generation()
        self.caption.setPlainText("")
        self.caption.setPlaceholderText("正在读取…")

        def load(progress):
            generation = load_generation(path) if media_kind(path) in ("image", "gif") else None
            return generation, self.read_caption(path)

        def finished(result, error):
            if self.request != request:
                return
            if error:
                self.caption.setPlaceholderText(str(error))
            else:
                self.generation, caption = result
                self.caption.setPlainText(caption)
                self.caption.setPlaceholderText("暂无同名 TXT")
            self.show_info()
            self.show_generation()

        self.studio.jobs.run(load, finished, priority=3)

    @staticmethod
    def read_caption(path):
        try:
            return path.with_suffix(".txt").read_text(encoding="utf-8-sig", errors="replace")
        except FileNotFoundError:
            return ""

    def refresh_caption(self):
        if self.path:
            try:
                self.caption.setPlainText(self.read_caption(self.path))
            except OSError:
                pass

    def show_info(self):
        width, height = self.generation.size if self.generation else (self.snapshot.get("width"), self.snapshot.get("height"))
        try:
            size = self.path.stat().st_size
        except OSError:
            size = 0
        size = f"{size / 1048576:.1f} MB" if size >= 1048576 else f"{size / 1024:.1f} KB"
        if width and height:
            divisor = math.gcd(width, height)
            self.file_info.setText(f"{width} × {height}  ·  {width // divisor}:{height // divisor}  ·  {size}")
        else:
            self.file_info.setText(size)
        source = self.generation.source if self.generation else self.snapshot.get("source")
        self.source.setText(source or "无生成来源信息")
        self.pick.setChecked(self.snapshot.get("flag") == "pick")
        self.reject.setChecked(self.snapshot.get("flag") == "reject")

    def show_generation(self):
        generation = self.generation
        self.stage.blockSignals(True)
        self.stage.clear()
        for stage in generation.stages if generation else ():
            self.stage.addItem(stage.title)
        self.stage.setEnabled(self.stage.count() > 1)
        if not self.stage.count():
            self.stage.addItem("无采样阶段")
        self.stage.blockSignals(False)
        while self.lora_box.count():
            self.lora_box.takeAt(0).widget().deleteLater()
        for entry in extract_summary(generation)["loras"] if generation else []:
            name = entry["name"]
            weights = [f"{tag} {entry[key]:g}" for tag, key in
                       (("M", "model_weight"), ("C", "clip_weight")) if entry[key] is not None]
            chip = button(action=lambda checked=False, name=name: self.studio.search_lora(name), role="loraChip")
            chip.setToolTip("\n".join((name, *weights)))
            chip.setAccessibleName(name)
            chip_box = layout(chip, False, spacing=4)
            chip_box.setContentsMargins(8, 3, 5, 3)
            chip_box.addWidget(LoraName(name), 1)
            for text in weights:
                weight = label(text, "loraWeight")
                weight.setFont(mono(11))
                chip_box.addWidget(weight)
            for i in range(chip_box.count()):
                chip_box.itemAt(i).widget().setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.lora_box.addWidget(chip)
        if not self.lora_box.count():
            self.lora_box.addWidget(label("未检测到 LoRA", "muted"))
        self.show_stage()

    def show_stage(self, *_):
        stages = self.generation.stages if self.generation else []
        index = self.stage.currentIndex()
        stage = stages[index] if 0 <= index < len(stages) else None
        params = {PARAM_NAMES.get(key.lower().replace(" ", "_"), key): value
                  for key, value in stage.params.items()} if stage else {}
        for key, widget in self.values.items():
            value = params.get(key, params.get("条件间 CFG") if key == "CFG" else None)
            widget.setText("—" if value is None else str(value))
            widget.setToolTip(widget.text())
        self.positive = (stage.positive or "") if stage else ""
        self.negative = (stage.negative or "") if stage else ""
        self.recolor()

    def recolor(self):
        p = colors(self)
        for name, viewer in self.prompt_editors.items():
            text = getattr(self, name)
            fragments = [f'<span style="color:{p.accent_text if part.startswith("<") else p.warning}">'
                         f'{html.escape(part)}</span>' if i % 2 else html.escape(part)
                         for i, part in enumerate(PROMPT_MARKS.split(text))]
            viewer.setHtml(f'<div style="color:{p.text}; white-space:pre-wrap;">' +
                           ("".join(fragments) if text else "—") + "</div>")

    def copy(self, text):
        QApplication.clipboard().setText(text)
        self.studio.notify("已复制到剪贴板")

    def copy_parameters(self):
        self.copy("\n".join(f"{key}  {widget.text()}" for key, widget in self.values.items()))

    def show_raw(self):
        raw = self.generation.raw if self.generation else {}
        parsed = {}
        for key, value in raw.items():
            try:
                parsed[key] = json.loads(value)
            except (ValueError, TypeError):
                parsed[key] = value
        dialog = QDialog(self)
        dialog.setWindowTitle("原始生成元数据")
        dialog.resize(780, 580)
        box = layout(dialog, margin=15)
        editor = QPlainTextEdit(json.dumps(parsed, ensure_ascii=False, indent=2))
        editor.setFont(mono())
        editor.setReadOnly(True)
        box.addWidget(editor, 1)
        box.addLayout(row(None, button("复制 JSON", lambda: self.copy(editor.toPlainText())), button("关闭", dialog.accept)))
        exec_dialog(dialog)
        dialog.deleteLater()

    def annotate(self, **values):
        if self.path:
            self.studio.annotate([self.path], **values)

    def toggle_flag(self, flag):
        self.annotate(flag="" if self.snapshot.get("flag") == flag else flag)

    def on_annotations(self, paths):
        if self.path in paths:
            self.set_path(self.path)

    def detect(self):
        if self.checking:
            return
        address = self.studio.settings.comfy_url
        self.checking = True
        self.detect_button.setEnabled(False)
        self.set_connection("检测中", "muted")

        def done(result, error):
            self.checking = False
            self.detect_button.setEnabled(True)
            if address != self.studio.settings.comfy_url:
                return
            ok, message = result if not error else (False, str(error))
            self.connection.setToolTip(message)
            self.set_connection("已连接" if ok else "未连接", "success" if ok else "danger")
            self.studio.notify(message, "success" if ok else "danger")

        self.studio.jobs.run(lambda progress: comfy_client.check_comfy_alive(address), done)

    def send(self):
        if not self.path or self.sending:
            return
        path, url, randomize = self.path, self.studio.settings.comfy_url, self.randomize.isChecked()
        self.sending = True
        self.send_button.setEnabled(False)

        def done(result, error):
            self.sending = False
            self.send_button.setEnabled(True)
            if error:
                message = str(error)
                if isinstance(error, comfy_client.ComfyConnectionError):
                    message += f"\n\n请确认 ComfyUI 已启动，并检查服务地址 {url}。默认地址为 127.0.0.1:8188。"
                    if url == self.studio.settings.comfy_url:
                        self.set_connection("未连接", "danger")
                elif isinstance(error, comfy_client.ComfyPayloadError) and "workflow.json" not in message:
                    message += "\n\n如果图像带有工作流数据，可尝试使用「导出 workflow.json」后手动拖入 ComfyUI。"
                self.failed.emit(message)
                error_dialog(self, "ComfyUI 打开工作流失败", message)
            else:
                if url == self.studio.settings.comfy_url:
                    self.set_connection("已连接", "success")
                mode = result.get("mode")
                name = str(result.get("name") or path.name)
                self.submitted.emit(name)
                if mode == "bridge":
                    clients = int(result.get("clients") or 0)
                    if clients > 0:
                        self.studio.notify(f"已将工作流加载到 ComfyUI 画布  ·  {name}", "success")
                    else:
                        self.studio.notify(f"已发送工作流（请先在浏览器打开 ComfyUI 页面） ·  {name}", "warning")
                else:
                    workflow_json = str(result.get("workflow_json") or "")
                    if workflow_json:
                        QApplication.clipboard().setText(workflow_json)
                    self.studio.notify(
                        f"已复制工作流到剪贴板 · 在 ComfyUI 画布按 Ctrl+V 即可加载 ({name})（安装 studio_bridge 后可直达画布）",
                        "success",
                    )

        self.studio.jobs.run(lambda progress: comfy_client.open_in_comfyui(path, url, randomize_seed=randomize), done)

    def export(self, target=None):
        if not self.path:
            return None
        if not isinstance(target, (Path, str)):
            target = choose_export(self, "导出 ComfyUI 工作流", self.path.parent / "workflow.json", [("JSON (*.json)", ".json")])
        if target:
            try:
                result = comfy_client.export_workflow_json(self.path, target)
            except (OSError, ValueError) as error:
                error_dialog(self, "无法导出工作流", error)
            else:
                self.studio.notify(f"已导出 {result.name}", "success")
                return result
        return None
