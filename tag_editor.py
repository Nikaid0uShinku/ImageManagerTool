"""Edit comma-separated training captions stored beside the images."""

import os
import re
import tempfile
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import ttk

from PIL import Image, ImageTk

import dialogs
from gallery import Gallery
from library import load_preview
from ui import FONT, RoundedPanel


TAG_ORDERS = ("频率 ↓", "频率 ↑", "字母 A–Z", "字母 Z–A")


def split_tags(text):
    return tuple(part.strip() for part in re.split(r"[,，\r\n]+", text) if part.strip())


def sorted_tags(tags, counts, order):
    tags = sorted(tags, key=lambda tag: (tag.casefold(), tag), reverse=order == TAG_ORDERS[3])
    if order in TAG_ORDERS[:2]:
        tags.sort(key=counts.__getitem__, reverse=order == TAG_ORDERS[0])
    return tuple(tags)


def read_captions(photos):
    tags, originals, errors = {}, {}, {}
    for sidecar in dict.fromkeys(photo.path.with_suffix(".txt") for photo in photos):
        try:
            try:
                raw = sidecar.read_bytes()
            except FileNotFoundError:
                raw = None
            text = raw.decode("utf-8-sig") if raw is not None else ""
        except (OSError, UnicodeError) as error:
            errors[sidecar] = str(error)
            continue
        originals[sidecar] = raw
        tags[sidecar] = split_tags(text)
    return tags, originals, errors


def write_captions(changes):
    saved, errors = {}, {}
    for path, (original, tags) in changes.items():
        data = ", ".join(tags).encode("utf-8")
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as handle:
                temp = Path(handle.name)
                handle.write(data)
            try:
                current = path.read_bytes()
            except FileNotFoundError:
                current = None
            if current != original:
                raise OSError("TXT 已在外部修改，请核对后重新读取")
            if original is None and os.name == "nt":
                temp.rename(path)
            elif original is None:
                os.link(temp, path)
            else:
                os.replace(temp, path)
            saved[path] = data
        except OSError as error:
            errors[path] = str(error)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    return saved, errors


class TagEditor:
    def __init__(self, app, folder, photos, initial=None, *, from_detail=False):
        self.app, self.folder, self.photos = app, folder, tuple(photos)
        self.initial = initial
        self.tags, self.originals, self.baseline, self.errors = {}, {}, {}, {}
        self.counts = Counter()
        self.dirty = set()
        self.closed = False
        self.current = None
        self.preview = self.preview_tk = None
        self.preview_job = self.stats_job = None
        self.busy = False
        self.batch_panel = None
        self.frame = page = ttk.Frame(app.pages, padding=(19, 13, 19, 10), style="Page.TFrame")
        self.p = app.p
        self.sort = tk.StringVar(page, TAG_ORDERS[0])
        self.tag_query = tk.StringVar(page)
        self.include = tk.StringVar(page)
        self.exclude = tk.StringVar(page)
        self.match = tk.StringVar(page, "全部匹配")
        self.caption_filter = tk.StringVar(page, "全部 TXT")
        self.status = tk.StringVar(page)
        self.image_count = tk.StringVar(page)
        self.image_name = tk.StringVar(page, "选择图片")
        self.caption_name = tk.StringVar(page)
        self.build(from_detail)
        self.set_palette(app.p)
        self.reload()

    def build(self, from_detail):
        page = self.frame
        header = ttk.Frame(page, style="Page.TFrame")
        header.pack(fill="x", pady=(0, 10))
        back = "‹ 返回浏览" if from_detail else "‹ 文件夹"
        ttk.Button(header, text=back, style="Page.TButton", command=self.app.leave_tags).pack(side="left", padx=(0, 13))
        self.save_button = ttk.Button(header, text="保存 TXT", style="PageAccent.TButton", command=self.save)
        self.save_button.pack(side="right")
        self.reload_button = ttk.Button(header, text="重新读取", style="Page.TButton", command=self.reload)
        self.reload_button.pack(side="right", padx=6)
        text = "还原窗口  F11" if self.app.maximized else "最大化  F11"
        self.maximize_button = ttk.Button(header, text=text, style="Page.TButton", command=self.app.toggle_maximized)
        self.maximize_button.pack(side="right")
        ttk.Label(header, text="标签编辑器", style="Page.TLabel", font=(FONT, 17, "bold")).pack(side="left")
        ttk.Label(header, text=self.folder.name or str(self.folder), style="PageMuted.TLabel", width=1, anchor="w").pack(
            side="left", fill="x", expand=True, padx=12)

        footer = ttk.Label(page, style="PageMuted.TLabel", textvariable=self.status, anchor="w")
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        self.panes = panes = ttk.Panedwindow(page, orient="horizontal")
        panes.pack(fill="both", expand=True)
        images = ttk.Frame(panes, style="Page.TFrame", width=390)
        self.current_panel = RoundedPanel(panes, self.p, width=325)
        self.tag_panel = RoundedPanel(panes, self.p, width=265)
        for panel, weight in ((images, 3), (self.current_panel, 3), (self.tag_panel, 2)):
            panel.pack_propagate(False)
            panes.add(panel, weight=weight)

        for title, variable in (("包含标签", self.include), ("排除标签", self.exclude)):
            row = ttk.Frame(images, style="Page.TFrame")
            row.pack(fill="x", pady=(0, 4))
            ttk.Label(row, text=title, style="PageMuted.TLabel").pack(side="left", padx=(3, 7))
            entry = ttk.Entry(row, textvariable=variable, width=1)
            entry.pack(side="left", fill="x", expand=True)
            entry.bind("<Return>", lambda _: self.apply_filter())
        filters = ttk.Frame(images, style="Page.TFrame")
        filters.pack(fill="x", pady=(1, 7))
        for variable, values in ((self.match, ("全部匹配", "任一匹配")),
                                 (self.caption_filter, ("全部 TXT", "缺少 TXT", "没有标签", "读取失败"))):
            box = ttk.Combobox(filters, textvariable=variable, values=values, width=9,
                               state="readonly", style="Page.TCombobox")
            box.pack(side="left", padx=(0, 4))
            box.bind("<<ComboboxSelected>>", lambda _: self.apply_filter())
        ttk.Button(filters, text="筛选", style="Tool.TButton", command=self.apply_filter).pack(side="left")
        ttk.Button(filters, text="清空", style="Tool.TButton", command=self.clear_filter).pack(side="left", padx=3)
        ttk.Label(images, textvariable=self.image_count, style="PageMuted.TLabel").pack(anchor="w", padx=3)
        self.gallery = Gallery(images, self.p, self.app.submit, self.select_photo, lambda _: self.text.focus_set(),
                               lambda *_: None)
        self.gallery.min_card_width = 150
        self.gallery.max_columns = 3
        self.gallery.pack(fill="both", expand=True, pady=(4, 0))

        current = self.current_panel.body
        ttk.Label(current, textvariable=self.image_name, style="Section.TLabel", width=1, anchor="w").pack(fill="x")
        self.preview_canvas = tk.Canvas(current, highlightthickness=0, height=145, width=50)
        self.preview_canvas.bind("<Configure>", lambda _: self.schedule_preview())
        caption = ttk.Frame(current)
        caption.pack(side="bottom", fill="x")
        ttk.Label(caption, textvariable=self.caption_name, style="Muted.TLabel", anchor="w", width=1).pack(fill="x")
        edit = ttk.Frame(caption)
        edit.pack(fill="x", pady=(5, 6))
        self.text = tk.Text(edit, height=7, width=12, wrap="word", padx=8, pady=6, undo=True,
                            relief="flat", highlightthickness=1, font=(FONT, 10), state="disabled")
        scrollbar = ttk.Scrollbar(edit, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="x", expand=True)
        self.text.bind("<<Modified>>", self.text_changed)
        self.caption_counter = ttk.Label(caption, style="Muted.TLabel")
        self.caption_counter.pack(anchor="w")
        self.preview_canvas.pack(fill="both", expand=True, pady=(7, 10))

        stats = self.tag_panel.body
        ttk.Label(stats, text="标签统计", style="Section.TLabel").pack(anchor="w")
        ttk.Label(stats, text="搜索标签", style="Muted.TLabel").pack(anchor="w", pady=(7, 0))
        search = ttk.Entry(stats, textvariable=self.tag_query, width=1)
        search.pack(fill="x", pady=(2, 4))
        self.tag_query.trace_add("write", lambda *_: self.schedule_stats())
        order = ttk.Combobox(stats, textvariable=self.sort, values=TAG_ORDERS, state="readonly", width=9)
        order.pack(fill="x", pady=(4, 7))
        order.bind("<<ComboboxSelected>>", lambda _: self.refresh_stats())
        listing = ttk.Frame(stats)
        self.table = ttk.Treeview(listing, columns=("used", "current"), show="tree headings", selectmode="extended",
                                  height=6)
        self.table.heading("#0", text="标签", anchor="w")
        self.table.heading("used", text="总次数")
        self.table.heading("current", text="本图")
        self.table.column("#0", width=110, minwidth=58, stretch=True)
        self.table.column("used", width=57, minwidth=57, stretch=False, anchor="center")
        self.table.column("current", width=45, minwidth=45, stretch=False, anchor="center")
        scrollbar = ttk.Scrollbar(listing, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)
        self.table.bind("<Double-Button-1>", lambda _: self.use_tags(self.include))
        actions = ttk.Frame(stats)
        ttk.Button(actions, text="包含所选", style="Tool.TButton", command=lambda: self.use_tags(self.include)).pack(side="left")
        ttk.Button(actions, text="排除所选", style="Tool.TButton", command=lambda: self.use_tags(self.exclude)).pack(side="left", padx=3)
        self.batch_button = ttk.Button(stats, text="批量编辑…", style="Accent.TButton", command=self.toggle_batch)
        self.batch_button.pack(side="bottom", fill="x", pady=(7, 0))
        actions.pack(side="bottom", fill="x", pady=(7, 0))
        listing.pack(fill="both", expand=True)

    def set_palette(self, p):
        self.p = p
        self.current_panel.set_palette(p)
        self.tag_panel.set_palette(p)
        if self.batch_panel is not None:
            self.batch_panel.set_palette(p)
        self.gallery.set_palette(p)
        self.preview_canvas.configure(background=p["preview"])
        self.text.configure(background=p["field"], foreground=p["text"], insertbackground=p["text"],
                            highlightbackground=p["line"], highlightcolor=p["accent"],
                            selectbackground=p["selection"], selectforeground=p["selection_text"])

    def set_status(self, message=""):
        if not message:
            message = f"{len(self.dirty):,} 个 TXT 待保存"
            if self.errors:
                message += f"  ·  {len(self.errors):,} 个 TXT 无法读取"
        self.status.set(message)
        self.save_button.state(["!disabled"] if not self.busy and self.dirty else ["disabled"])
        self.reload_button.state(["disabled"] if self.busy else ["!disabled"])
        self.batch_button.state(["!disabled"] if self.batch_panel or (not self.busy and self.gallery.photos) else ["disabled"])
        self.text.configure(state="normal" if not self.busy and self.current in self.tags else "disabled")
        if self.batch_panel is not None:
            self.update_batch_scope()

    def reload(self):
        if self.busy:
            return
        self.stage_caption()
        if self.dirty and not dialogs.askyesno("重新读取 TXT", "重新读取会丢弃尚未保存的标签修改，继续吗？",
                                               parent=self.frame, default="no"):
            return
        self.close_batch()
        self.busy = True
        self.set_status("正在读取 TXT…")
        self.app.submit(lambda: read_captions(self.photos), self.loaded)

    def loaded(self, result, error):
        self.busy = False
        if error:
            self.set_status(f"读取失败：{error}")
            return
        self.tags, self.originals, self.errors = result
        self.counts = Counter(tag for tags in self.tags.values() for tag in tags)
        self.baseline = self.tags.copy()
        self.dirty.clear()
        self.current = None
        self.text.edit_modified(False)
        self.apply_filter()
        if self.initial is not None:
            self.focus_photo(self.initial)
            self.initial = None
        self.refresh_stats()

    def focus_photo(self, path, reveal=False):
        if self.busy:
            self.initial = path
            return
        index = next((i for i, photo in enumerate(self.gallery.photos) if photo.path == path), None)
        if index is None and reveal:
            self.clear_filter()
            self.focus_photo(path)
        elif index is not None:
            self.gallery.set_selection(index)
            self.gallery.see(index)

    def apply_filter(self):
        if self.busy:
            return
        self.stage_caption()
        include = set(split_tags(self.include.get()))
        exclude = set(split_tags(self.exclude.get()))
        match_all = self.match.get() == "全部匹配"
        state = self.caption_filter.get()
        matches = []
        for photo in self.photos:
            path = photo.path.with_suffix(".txt")
            tags = self.tags.get(path)
            if state == "缺少 TXT" and (path not in self.originals or self.originals[path] is not None):
                continue
            if state == "没有标签" and tags != ():
                continue
            if state == "读取失败" and path not in self.errors:
                continue
            values = set(tags or ()) if include or exclude else set()
            if include and not (include <= values if match_all else include & values):
                continue
            if exclude & values:
                continue
            matches.append(photo)
        self.gallery.set_items(matches, "没有符合筛选条件的图片", choose_first=True)
        self.image_count.set(f"{len(matches):,} / {len(self.photos):,} 张图片")
        self.set_status()

    def clear_filter(self):
        self.include.set("")
        self.exclude.set("")
        self.caption_filter.set("全部 TXT")
        self.apply_filter()

    def use_tags(self, variable):
        tags = [self.table.item(row, "text") for row in self.table.selection()]
        if tags:
            variable.set(", ".join(tags))
            self.apply_filter()

    def select_photo(self, photo, _number):
        self.stage_caption()
        self.current = photo.path.with_suffix(".txt") if photo else None
        self.image_name.set(photo.path.name if photo else "选择图片")
        self.show_caption()
        self.schedule_stats()
        self.preview = self.preview_tk = None
        self.schedule_preview()
        if photo:
            path = photo.path

            def ready(image, _error):
                if self.closed:
                    return
                index = self.gallery.current
                if index is not None and self.gallery.photos[index].path == path:
                    self.preview = image
                    self.schedule_preview()

            self.app.submit(lambda: load_preview(path, (1050, 1050)), ready, thumbnails=True)

    def show_caption(self):
        path = self.current
        tags = self.tags.get(path, ())
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", ", ".join(tags))
        self.text.edit_reset()
        self.text.edit_modified(False)
        self.show_caption_status()
        self.set_status()

    def show_caption_status(self):
        path = self.current
        if path is None:
            status = ""
        elif path in self.errors:
            status = f"{path.name}  ·  读取失败"
        else:
            status = path.name
            if path in self.dirty:
                status += "  ·  待保存"
            elif self.originals[path] is None:
                status += "  ·  尚未创建"
        self.caption_name.set(status)
        count = len(self.tags.get(path, ()))
        self.caption_counter.configure(text=f"{count:,} 个标签 · 逗号或换行分隔" if path in self.tags else "")

    def text_changed(self, _event):
        self.stage_caption()

    def stage_caption(self):
        if self.busy or self.current not in self.tags or not self.text.edit_modified():
            return
        self.text.edit_modified(False)
        self.update_tags(self.current, split_tags(self.text.get("1.0", "end-1c")))
        self.show_caption_status()
        self.schedule_stats()
        self.set_status()

    def update_tags(self, path, tags):
        self.counts.subtract(self.tags[path])
        self.counts.update(tags)
        for tag in set(self.tags[path]):
            if self.counts[tag] == 0:
                del self.counts[tag]
        self.tags[path] = tags
        if tags != self.baseline[path]:
            self.dirty.add(path)
        else:
            self.dirty.discard(path)

    def schedule_preview(self):
        if self.preview_job is None:
            self.preview_job = self.frame.after_idle(self.draw_preview)

    def draw_preview(self):
        self.preview_job = None
        canvas = self.preview_canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        canvas.delete("all")
        if self.preview is not None and width > 10 and height > 10:
            scale = min((width - 8) / self.preview.width, (height - 8) / self.preview.height)
            size = (max(1, round(self.preview.width * scale)), max(1, round(self.preview.height * scale)))
            image = self.preview.resize(size, Image.Resampling.LANCZOS)
            self.preview_tk = ImageTk.PhotoImage(image, master=canvas)
            canvas.create_image(width / 2, height / 2, image=self.preview_tk)

    def schedule_stats(self):
        if self.stats_job is None:
            self.stats_job = self.frame.after(90, self.refresh_stats)

    def refresh_stats(self):
        if self.stats_job is not None:
            self.frame.after_cancel(self.stats_job)
            self.stats_job = None
        counts = self.counts
        current = Counter(self.tags.get(self.current, ()))
        query = self.tag_query.get().strip().casefold()
        tags = sorted_tags((tag for tag in counts if query in tag.casefold()), counts, self.sort.get())
        selected = {self.table.item(row, "text") for row in self.table.selection()}
        scroll = self.table.yview()[0]
        self.table.delete(*self.table.get_children())
        for tag in tags:
            row = self.table.insert("", "end", text=tag, values=(counts[tag], current[tag]))
            if tag in selected:
                self.table.selection_add(row)
        self.table.yview_moveto(scroll)

    def toggle_batch(self):
        if self.batch_panel is not None:
            self.close_batch()
            return
        if self.busy:
            return
        self.stage_caption()
        self.batch_panel = panel = RoundedPanel(self.frame, self.p, inset=12)
        panel.pack(side="bottom", fill="x", before=self.panes, pady=(9, 0))
        self.batch_button.configure(text="收起批量编辑")
        form = panel.body
        scopes = ("筛选结果", "选中的图片")
        self.batch_scope = tk.StringVar(panel, scopes[int(len(self.gallery.selected) > 1)])
        self.batch_count = tk.StringVar(panel)
        operation = tk.StringVar(panel, "追加标签")
        sort = tk.StringVar(panel, TAG_ORDERS[2])
        find, text = tk.StringVar(panel), tk.StringVar(panel)
        status = tk.StringVar(panel)
        toolbar = ttk.Frame(form)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="批量编辑标签", style="Section.TLabel").pack(side="left", padx=(0, 13))
        for var, values in ((self.batch_scope, scopes), (operation, ("追加标签", "插入到开头", "替换或删除", "按顺序排列"))):
            control = ttk.Combobox(toolbar, textvariable=var, values=values, state="readonly", width=12)
            control.pack(side="left", padx=(0, 6))
        ttk.Label(toolbar, textvariable=self.batch_count, style="Muted.TLabel").pack(side="left", padx=4)
        fields = ttk.Frame(form)
        fields.pack(fill="x", pady=(7, 0))
        ttk.Label(form, textvariable=status, style="Muted.TLabel").pack(anchor="w")

        def layout(*_):
            for widget in fields.winfo_children():
                widget.destroy()
            mode = operation.get()
            if mode == "按顺序排列":
                ttk.Combobox(fields, textvariable=sort, values=TAG_ORDERS, state="readonly", width=13).pack(side="left")
            else:
                inputs = []
                if mode == "替换或删除":
                    inputs.append(("原标签（按逗号分隔）", find))
                label = "新标签（同序填写，留空删除）" if mode == "替换或删除" else "标签（逗号分隔）"
                inputs.append((label, text))
                for label, value in inputs:
                    column = ttk.Frame(fields)
                    column.pack(side="left", fill="x", expand=True, padx=(0, 7))
                    ttk.Label(column, text=label).pack(anchor="w")
                    entry = ttk.Entry(column, textvariable=value, width=1)
                    entry.pack(fill="x", pady=(2, 1))
                    entry.bind("<Return>", lambda _: apply())
            status.set("")

        def apply():
            if self.busy:
                return
            self.stage_caption()
            paths = self.batch_paths()
            sidecars = {path.with_suffix(".txt") for path in paths}.intersection(self.tags)
            if not sidecars:
                status.set("此范围内没有可编辑的 TXT。")
                return
            mode, additions, old = operation.get(), split_tags(text.get()), split_tags(find.get())
            replacement = {}
            if mode == "替换或删除":
                if not old or len(set(old)) != len(old) or (len(old) > 1 and additions and len(old) != len(additions)):
                    status.set("请填写不重复的原标签。多个标签同时替换时，新旧标签数量应一致。")
                    return
                values = (additions,) if len(old) == 1 else ((tag,) for tag in additions)
                replacement = dict.fromkeys(old, ())
                replacement.update(zip(old, values))
            if mode in ("追加标签", "插入到开头") and not additions:
                status.set("请输入要插入的标签。")
                return
            counts = self.counts
            changed = 0
            for path in sidecars:
                tags = self.tags[path]
                if mode == "按顺序排列":
                    updated = sorted_tags(tags, counts, sort.get())
                elif mode == "替换或删除":
                    updated = tuple(new for tag in tags for new in replacement.get(tag, (tag,)))
                else:
                    members = set(tags)
                    unique = tuple(tag for tag in dict.fromkeys(additions) if tag not in members)
                    updated = unique + tags if mode == "插入到开头" else tags + unique
                if updated != tags:
                    self.update_tags(path, updated)
                    changed += 1
            self.close_batch()
            self.show_caption()
            self.apply_filter()
            self.refresh_stats()
            self.set_status(f"本次修改 {changed:,} 个 TXT  ·  {len(self.dirty):,} 个待保存")

        self.batch_apply = ttk.Button(toolbar, text="应用", style="Accent.TButton", command=apply)
        self.batch_apply.pack(side="right")
        ttk.Button(toolbar, text="取消", style="Tool.TButton", command=self.close_batch).pack(side="right", padx=6)
        self.batch_scope.trace_add("write", lambda *_: self.update_batch_scope())
        operation.trace_add("write", layout)
        layout()
        self.update_batch_scope()

    def batch_paths(self):
        if self.batch_scope.get() == "选中的图片":
            return self.gallery.paths()
        return [photo.path for photo in self.gallery.photos]

    def update_batch_scope(self):
        count = len(self.gallery.selected) if self.batch_scope.get() == "选中的图片" else len(self.gallery.photos)
        self.batch_count.set(f"{count:,} 张图片")
        self.batch_apply.state(["!disabled"] if not self.busy and count else ["disabled"])

    def close_batch(self):
        if self.batch_panel is not None:
            self.batch_panel.destroy()
            self.batch_panel = None
            self.batch_button.configure(text="批量编辑…")

    def save(self):
        if self.busy:
            return
        self.stage_caption()
        if not self.dirty:
            return
        changes = {path: (self.originals[path], self.tags[path]) for path in sorted(self.dirty)}
        self.busy = True
        self.set_status(f"正在保存 {len(changes):,} 个 TXT…")
        self.app.submit(lambda: write_captions(changes), self.saved)

    def saved(self, result, error):
        self.busy = False
        if error:
            self.set_status(f"保存失败：{error}")
            return
        saved, errors = result
        for path, data in saved.items():
            self.originals[path] = data
            self.baseline[path] = self.tags[path]
            self.dirty.discard(path)
        self.apply_filter()
        if self.initial is not None:
            self.focus_photo(self.initial, reveal=True)
            self.initial = None
        self.set_status(f"已保存 {len(saved):,} 个 TXT" + (f"  ·  {len(errors):,} 个待处理" if errors else ""))
        if errors:
            details = "\n".join(f"{path.name}：{reason}" for path, reason in list(errors.items())[:6])
            dialogs.showwarning("部分 TXT 保存失败", details, parent=self.frame)

    def close(self):
        if self.busy:
            self.frame.bell()
            return False
        self.stage_caption()
        if self.dirty and not dialogs.askyesno("关闭标签编辑器", "还有未保存的标签修改，确定关闭吗？",
                                                parent=self.frame, default="no"):
            return False
        self.closed = True
        for job in (self.stats_job, self.preview_job):
            if job is not None:
                self.frame.after_cancel(job)
        self.frame.destroy()
        return True
