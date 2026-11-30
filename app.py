import ctypes
import os
import queue
import subprocess
import sys
import tkinter as tk
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, ttk

import math

from PIL import Image, ImageOps, ImageTk

import dialogs as messagebox
import motion
from category_ui import CategorySettings
from editor import Editor, load_layers
from gallery import Gallery
from library import (FOLDER_SORTS, IMAGE_EXTENSIONS, MEDIA_EXTENSIONS, folder_cover_photo, Library, Settings, alphabetic_key, checked_folder, group_folders,
                     load_preview, make_preview, move_photo, normalized, recycle_folder, scan, within)
from media import GifPlayback, media_kind, native_file
from viewer import Viewport
from pane_drag import PaneDrag
from metadata import read_generation
from ui import (FONT, MotionLayer, TitleBar, RoundedPanel, blend, label, replace_text, round_shape, rounded_image,
                setup_style, text_box, window_bitmap, window_handle, window_style)


class App:
    def __init__(self, root):
        self.root = root
        self.settings = Settings()
        self.p = setup_style(root, self.settings.theme)
        self.library = Library([], {}, [])
        self.jobs = ThreadPoolExecutor(max_workers=3)
        cores = getattr(os, "process_cpu_count", os.cpu_count)() or 2
        self.thumbnails = ThreadPoolExecutor(max_workers=max(1, min(4, cores // 2)))
        self.results = queue.SimpleQueue()
        self.outstanding_jobs = 0
        self.poll_job = None
        self.scanning = False
        self.rescan = False
        self.moving = False
        self.slide_job = None
        self.flight_cover = None
        self.flight_frame = None
        self.motion_bounds = None
        self.theme_cover = None
        self.theme_job = None
        self.loading_editor = False
        self.editor = None
        self.tag_editor = None
        self.deleting = False
        self.root_listing = None
        self.material_labels, self.material_paths = {}, {}
        self.folder_dates = {}
        self.folder_sort = tk.StringVar(root, self.settings.folder_sort)
        self.material_folder = tk.StringVar(root)
        self.maximized = False
        self.restore_on_escape = False
        self.folders, self.photos_by_folder = [], {}
        self.folder = None
        self.category_filter = ("all", "")
        self.home_search = ""
        self.category_buttons = {}
        self.drag_editor = None
        self.detail_sashes = None
        self.auto_fit_before = True
        self.transition_job = None
        self.preview_poster = None
        self.selected_photo = None
        self.preview_image = None
        self.viewer = Viewport()
        self.preview_error = False
        self.preview_tk = None
        self.metadata = None
        self.preview_requests = {}
        self.preview_rendering = None
        self.preview_rendered = None
        self.preview_source = None
        self.pane_drag = None
        self.dragging_sash = False
        self.filter_job = None
        self.preview_job = None
        self.gif_playback = None
        self.media_process = None
        self.prompt_size = 10
        self.status = tk.StringVar(root, "就绪")
        self.query = tk.StringVar(root)
        self.sort = tk.StringVar(root, "文件名 A–Z")
        self.heading = tk.StringVar(root, "全部文件夹")
        self.count = tk.StringVar(root)
        self.selection = tk.StringVar(root)
        self.photo_name = tk.StringVar(root, "未选择图片")
        self.photo_info = tk.StringVar(root)
        self.stage_var = tk.StringVar(root)
        self.stage_summary = tk.StringVar(root)
        self.caption = tk.StringVar(root, "Comfy图片管理工具")
        self.titlebar = None
        if os.name == "nt":
            self.titlebar = TitleBar(root, self.caption, self.close)
            root.configure(highlightthickness=1, highlightcolor=self.p["chrome_line"],
                           highlightbackground=self.p["chrome_line"])
        self.root.title(self.caption.get())
        self.root.geometry("1430x870")
        self.root.minsize(960, 655)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.build()
        self.apply_theme()
        self.refresh()

    def submit(self, work, callback, thumbnails=False):
        pool = self.thumbnails if thumbnails else self.jobs
        future = pool.submit(work)
        self.outstanding_jobs += 1
        future.add_done_callback(lambda result: self.results.put((callback, result)))
        if self.poll_job is None:
            self.poll_job = self.root.after(20, self.poll)

    def poll(self):
        deadline = time.perf_counter() + .007
        for _ in range(30):
            if time.perf_counter() >= deadline:
                break
            try:
                handler, future = self.results.get_nowait()
            except queue.Empty:
                break
            self.outstanding_jobs -= 1
            error = future.exception()
            try:
                handler(None if error else future.result(), error)
            except Exception:
                self.root.report_callback_exception(*sys.exc_info())
        self.poll_job = self.root.after(20, self.poll) if self.outstanding_jobs else None

    def build(self):
        p = self.p
        self.themed_labels = []
        foot = ttk.Frame(self.root, padding=(21, 5))
        foot.pack(side="bottom", fill="x")
        ttk.Label(foot, style="Muted.TLabel", textvariable=self.status, anchor="w").pack(side="left", fill="x", expand=True)
        self.footer_hint = ttk.Label(foot, style="Muted.TLabel")
        self.footer_hint.pack(side="right")
        self.pages = ttk.Frame(self.root, style="Page.TFrame")
        self.pages.pack(fill="both", expand=True)
        self.build_home(p)
        self.build_detail(p)
        self.home.pack(fill="both", expand=True)
        self.warm_up_detail()
        self.query.trace_add("write", self.queue_filter)
        self.rebuild_categories()

        def zoom_gallery(e):
            grid = self.gallery if self.folder is not None else self.folder_grid
            return grid.zoom_cards(e)
        self.root.bind_class("AlbumWheel", "<Control-MouseWheel>", zoom_gallery)
        def route_wheel(widget):
            widget.bindtags(("AlbumWheel", *widget.bindtags()))
            for child in widget.winfo_children():
                route_wheel(child)
        route_wheel(self.home)
        route_wheel(self.detail)
        self.root.bind("<F5>", lambda _: self.tag_editor.reload() if self.tag_editor else self.refresh())
        self.root.bind("<Control-m>", lambda event: self.move() if event.widget.winfo_toplevel() == self.root else None)
        self.root.bind("<Control-e>", lambda event: self.edit() if event.widget.winfo_toplevel() == self.root else None)
        self.root.bind("<Alt-Left>", lambda _: self.back_page())
        self.root.bind("<F11>", self.toggle_maximized)
        self.root.bind("<Escape>", self.escape)
        self.root.bind("<Configure>", self.window_motion_changed, add="+")
        self.root.bind("<Map>", self.window_motion_changed, add="+")
        self.root.bind("<Unmap>", self.window_motion_changed, add="+")
        for key, method in (("<Control-z>", "undo"), ("<Control-y>", "redo"), ("<Control-s>", "export")):
            self.root.bind(key, lambda e, action=method: self.editor_shortcut(e, action))
        self.root.bind_all("<Map>", lambda e: self.root.after_idle(lambda: window_style(e.widget, self.p))
                           if isinstance(e.widget, (tk.Tk, tk.Toplevel))
                           and not getattr(e.widget, "plain", False) else None, add="+")

    def warm_up_detail(self):
        """Lay the detail page out once *behind* the visible page.

        The first switch to the detail page otherwise pays for Tk's geometry pass
        and for the first paint of every rounded panel inside the click handler,
        which showed up as a ~280 ms freeze before the cover started moving.

        The page is placed and lowered below the home page instead of being packed,
        so the warm-up never becomes visible: packing it (even for one callback)
        made the window flash between pages at startup.
        """
        try:
            self.detail.place(x=0, y=0, relwidth=1, relheight=1)
            self.detail.lower(self.home)
            self.detail.update_idletasks()
        except tk.TclError:
            pass
        finally:
            self.detail.place_forget()

    def search_field(self, parent, title):
        row = ttk.Frame(parent, style="Page.TFrame")
        ttk.Label(row, style="PageMuted.TLabel", text=title).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="清除", style="Quiet.TButton", command=lambda: self.query.set("")).pack(side="right", padx=(5, 0))
        ttk.Entry(row, width=18, textvariable=self.query).pack(side="left", fill="x", expand=True)
        return row

    def build_home(self, p):
        self.home = ttk.Frame(self.pages, style="Page.TFrame", padding=(20, 19, 20, 16))
        top = ttk.Frame(self.home, style="Page.TFrame", padding=(0, 0, 0, 12))
        top.pack(fill="x")
        self.theme_button = ttk.Button(top, style="Page.TButton", command=self.toggle_theme)
        self.theme_button.pack(side="right", padx=(8, 0))
        self.refresh_button = ttk.Button(top, text="刷新", style="Page.TButton", command=self.refresh)
        self.refresh_button.pack(side="right", padx=(8, 0))
        ttk.Button(top, text="管理根目录", style="Page.TButton", command=self.manage_roots).pack(side="right", padx=(8, 0))
        ttk.Button(top, text="＋ 添加根目录", style="PageAccent.TButton", command=self.add_root).pack(side="right")

        self.sidebar = RoundedPanel(self.home, p, width=self.settings.category_width)
        self.sidebar.pack(side="left", fill="y", padx=(0, 22))
        self.sidebar.pack_propagate(False)
        side = self.sidebar.body
        ttk.Label(side, text="文件夹分类", style="Section.TLabel").pack(anchor="w", padx=7, pady=(1, 12))
        self.gear = ttk.Button(side, text="⚙", style="Gear.TButton", command=lambda: self.category_settings.toggle())
        self.gear.pack(side="bottom", anchor="w", pady=(9, 0))
        self.gear.bind("<Enter>", lambda _: self.footer_hint.configure(text="管理分类"))
        self.gear.bind("<Leave>", lambda _: self.category_settings.hint())
        self.category_settings = CategorySettings(side, self)
        self.category_canvas = tk.Canvas(side, background=p["panel"], width=148, highlightthickness=0, borderwidth=0,
                                         yscrollincrement=21)
        scroller = ttk.Scrollbar(side, orient="vertical", command=self.category_canvas.yview)
        self.category_canvas.pack(side="left", fill="both", expand=True)
        def sidebar_scrollbar(first, last):
            scroller.set(first, last)
            if float(first) == 0 and float(last) == 1:
                scroller.pack_forget()
            elif not scroller.winfo_manager():
                scroller.pack(side="right", fill="y", before=self.category_canvas)

        self.category_canvas.configure(yscrollcommand=sidebar_scrollbar)
        self.category_items = ttk.Frame(self.category_canvas)
        item = self.category_canvas.create_window(0, 0, window=self.category_items, anchor="nw")
        self.category_canvas.bind("<Configure>", lambda event: self.category_canvas.itemconfigure(item, width=event.width))
        self.category_items.bind("<Configure>", lambda _: self.category_canvas.configure(
            scrollregion=self.category_canvas.bbox("all")))
        self.category_canvas.bind("<MouseWheel>", self.category_scroll)

        main = ttk.Frame(self.home, style="Page.TFrame")
        main.pack(side="left", fill="both", expand=True)
        header = ttk.Frame(main, style="Page.TFrame")
        header.pack(fill="x", pady=(0, 16), padx=3)
        title = ttk.Frame(header, style="Page.TFrame")
        title.pack(side="left", fill="x", expand=True)
        self.home_title = ttk.Label(title, style="Page.TLabel", textvariable=self.heading, font=(FONT, 21, "bold"),
                                    anchor="w", width=1)
        self.home_title.pack(fill="x")
        ttk.Label(title, style="PageMuted.TLabel", textvariable=self.count).pack(anchor="w", pady=(3, 0))
        folder_sort = ttk.Combobox(header, textvariable=self.folder_sort, values=FOLDER_SORTS, width=12,
                                   style="Page.TCombobox", state="readonly")
        folder_sort.pack(side="right", padx=(10, 0))
        folder_sort.bind("<<ComboboxSelected>>", self.sort_folders)
        self.search_field(header, "搜索文件夹").pack(side="right")
        self.folder_grid = Gallery(main, p, self.submit, lambda *_: self.category_settings.hint(), self.open_folder,
                                   self.folder_menu, self.add_root, folders=True, on_drag=self.category_settings.drop_folders)
        self.folder_grid.on_hover = self.folder_hover
        self.folder_grid.pack(fill="both", expand=True)

    def folder_hover(self, path):
        if path and not self.category_settings.editing and not self.folder_grid.selected:
            self.footer_hint.configure(text=str(path))
        else:
            self.category_settings.hint()

    def build_detail(self, p):
        self.detail = ttk.Frame(self.pages, style="Page.TFrame", padding=(19, 13, 19, 10))
        heading = ttk.Frame(self.detail, style="Page.TFrame")
        heading.pack(fill="x", pady=(0, 12))
        self.back = ttk.Button(heading, text="‹ 文件夹", style="Page.TButton", command=self.back_page)
        self.back.pack(side="left", padx=(0, 13))
        self.maximize_button = ttk.Button(heading, text="最大化  F11", style="Page.TButton", command=self.toggle_maximized)
        self.source_button = ttk.Button(heading, text="收起素材栏", style="Page.TButton", command=self.toggle_materials)
        title = ttk.Frame(heading, style="Page.TFrame")
        title.pack(side="left", fill="x", expand=True)
        self.folder_title = tk.StringVar(self.root)
        self.folder_path = tk.StringVar(self.root)
        ttk.Label(title, style="Page.TLabel", textvariable=self.folder_title, font=(FONT, 15, "bold"),
                  width=1, anchor="w").pack(fill="x")
        ttk.Label(title, style="PageMuted.TLabel", textvariable=self.folder_path, font=(FONT, 9),
                  width=1, anchor="w").pack(fill="x")
        self.edit_button = ttk.Button(heading, text="编辑图片", style="PageAccent.TButton", command=self.edit)
        self.edit_button.pack(side="right")
        self.move_button = ttk.Button(heading, text="移动到…", style="Page.TButton", command=self.move)
        self.move_button.pack(side="right", padx=7)
        self.tag_button = ttk.Button(heading, text="标签编辑器", style="Page.TButton", command=self.open_tags)
        self.tag_button.pack(side="right")
        ttk.Label(heading, style="PageMuted.TLabel", textvariable=self.selection).pack(side="right", padx=8)

        self.detail_pane = ttk.Panedwindow(self.detail, orient="horizontal")
        self.detail_pane.pack(fill="both", expand=True)
        self.left_pane = ttk.Panedwindow(self.detail_pane, orient="vertical", width=764)
        self.detail_pane.add(self.left_pane, weight=3)
        self.preview_panel = RoundedPanel(self.left_pane, p, height=335, inset=11)
        self.preview_panel.pack_propagate(False)
        self.left_pane.add(self.preview_panel, weight=3)
        self.metadata_panel = RoundedPanel(self.left_pane, p, height=307, inset=11)
        self.metadata_panel.pack_propagate(False)
        self.left_pane.add(self.metadata_panel, weight=2)
        self.inspector = ttk.Frame(self.metadata_panel.body)
        self.inspector.place(x=0, y=0, relwidth=1, relheight=1)
        self.build_inspector(self.preview_panel.body)

        thumbs = ttk.Frame(self.detail_pane, style="Page.TFrame", width=455, padding=(9, 0, 0, 0))
        self.thumbs = thumbs
        thumbs.pack_propagate(False)
        self.detail_pane.add(thumbs, weight=2)
        self.thumb_content = thumbs = ttk.Frame(self.thumbs, style="Page.TFrame")
        thumbs.place(x=0, y=0, relwidth=1, relheight=1)
        self.material_choice = ttk.Combobox(thumbs, textvariable=self.material_folder, state="readonly", style="Page.TCombobox")
        self.material_choice.bind("<<ComboboxSelected>>", lambda _: self.apply_filter(keep=False))
        header = ttk.Frame(thumbs, style="Page.TFrame", padding=(4, 2, 12, 5))
        header.pack(fill="x")
        self.image_count = tk.StringVar(self.root)
        ttk.Label(header, style="Page.TLabel", textvariable=self.image_count, font=(FONT, 11, "bold")).pack(side="left")
        choice = ttk.Combobox(header, textvariable=self.sort, state="readonly", width=13, style="Page.TCombobox",
                              values=("文件名 A–Z", "修改时间 ↓", "修改时间 ↑"))
        choice.pack(side="right")
        choice.bind("<<ComboboxSelected>>", lambda _: self.apply_filter())
        self.search_field(thumbs, "查找文件").pack(fill="x", padx=(4, 12), pady=(0, 7))
        self.gallery = Gallery(thumbs, p, self.submit, self.select_photo, None, self.gallery_menu,
                               on_drag=self.drag_photos)
        self.gallery.pack(fill="both", expand=True)

        for pane in (self.left_pane, self.detail_pane):
            pane.bind("<ButtonPress-1>", self.start_sash, add="+")
            pane.bind("<B1-Motion>", self.move_sash, add="+")
            pane.bind("<ButtonRelease-1>", self.end_sash, add="+")

    def start_sash(self, e):
        if str(e.widget.identify(e.x, e.y)).isdigit() and not self.editor:
            self.dragging_sash = self.gallery.resizing = True
            try:
                self.pane_drag = PaneDrag(self, e)
            except (OSError, tk.TclError):
                return
            return "break"

    def move_sash(self, event):
        if self.pane_drag:
            return self.pane_drag.move(event)

    def end_sash(self, event, commit=True):
        if self.dragging_sash:
            proxy = self.pane_drag
            self.pane_drag = None
            self.dragging_sash = self.gallery.resizing = False
            if proxy:
                if commit:
                    proxy.move(event)
                proxy.finish(commit)
            self.gallery.schedule()
            self.schedule_preview()
            if proxy:
                return "break"

    def custom_label(self, parent, text, **kw):
        widget = label(parent, text, self.p, **kw)
        self.themed_labels.append((widget, kw.get("bg", "panel"), kw.get("fg", "text")))
        return widget

    def build_inspector(self, preview_area):
        parent, p = self.inspector, self.p
        heading = ttk.Frame(preview_area)
        heading.pack(fill="x", pady=(0, 7))
        names = ttk.Frame(heading)
        names.pack(side="left", fill="x", expand=True)
        self.name_label = self.custom_label(names, "", width=1, textvariable=self.photo_name, anchor="w", bold=True)
        self.name_label.pack(fill="x")
        self.detail_label = self.custom_label(names, "", textvariable=self.photo_info, anchor="w", fg="muted", size=9)
        self.detail_label.pack(fill="x", pady=(2, 0))
        self.open_button = ttk.Button(heading, text="查看原图", command=self.open_selected, style="Tool.TButton", state="disabled")
        self.open_button.pack(side="right")
        self.preview_scale_label = tk.StringVar(self.root,value="适合")
        self.fit_view = ttk.Button(heading,textvariable=self.preview_scale_label,style="Tool.TButton",command=self.reset_preview)
        self.fit_view.pack(side="right",padx=5)
        self.gif_button = ttk.Button(heading, text="播放 GIF", style="Tool.TButton", command=self.toggle_gif)
        self.preview = tk.Canvas(preview_area, width=20, background=p["panel"], highlightthickness=0, borderwidth=0)
        self.preview.pack(fill="both", expand=True)
        self.preview_backdrop = None
        self.preview_step_layout = None
        self.preview_bitmap = self.preview.create_image(0, 0, anchor="nw")
        self.preview_hint = self.preview.create_text(0, 0, font=(FONT, 10))
        for name, delta in (("prev", -1), ("next", 1)):
            self.preview.tag_bind(name, "<Button-1>", lambda _e, d=delta: self.step_photo(d))
            self.preview.tag_bind(name, "<Enter>", lambda _e: self.preview.configure(cursor="hand2"))
            self.preview.tag_bind(name, "<Leave>", lambda _e: self.preview.configure(cursor=""))
        self.preview.bind("<Configure>", lambda _: self.schedule_preview())
        self.preview.bind("<MouseWheel>", self.zoom_preview)
        self.preview.bind("<Control-MouseWheel>", lambda e: self.gallery.zoom_cards(e))
        self.preview.bind("<ButtonPress-1>", lambda e: self.pan_preview(e, True))
        self.preview.bind("<B1-Motion>", lambda e: self.pan_preview(e, False))

        controls = ttk.Frame(parent)
        controls.pack(fill="x", pady=(0, 5))
        ttk.Label(controls, text="生成参数", style="Inspector.TLabel").pack(side="left", padx=(0, 9))
        self.stages = ttk.Combobox(controls, textvariable=self.stage_var, state="disabled", width=24)
        self.stages.pack(side="left", fill="x", expand=True)
        self.stages.bind("<<ComboboxSelected>>", lambda _: self.show_stage())
        for text, delta in (("字大", 1), ("字小", -1)):
            ttk.Button(controls, text=text, style="Tool.TButton", command=lambda step=delta: self.resize_prompts(step)).pack(
                side="right", padx=(5, 0))
        ttk.Label(parent, style="Muted.TLabel", textvariable=self.stage_summary).pack(fill="x", pady=(0, 6))

        self.tabs = ttk.Notebook(parent)
        self.tabs.pack(fill="both", expand=True)
        self.tabs.bind("<<NotebookTabChanged>>", lambda _: self.show_raw() if self.tabs.index("current") == 2 else None)
        prompt_tab, params_tab, raw_tab = (ttk.Frame(self.tabs, padding=(0, 6)) for _ in range(3))
        for tab, name in ((prompt_tab, "提示词"), (params_tab, "采样参数"), (raw_tab, "原始数据")):
            self.tabs.add(tab, text=name)
        self.prompt_text = []
        prompt_tab.columnconfigure(0, weight=1)
        for row, title in enumerate(("正面提示词", "负面提示词")):
            prompt_tab.rowconfigure(row, weight=1, uniform="prompt")
            block = ttk.Frame(prompt_tab)
            block.grid(row=row, column=0, sticky="nsew", pady=(0, 4))
            header = ttk.Frame(block)
            header.pack(fill="x")
            ttk.Label(header, text=title, style="Negative.TLabel" if row else "Positive.TLabel").pack(side="left")
            content = self.scrolled_text(block, 1)
            ttk.Button(header, text="复制", style="Tool.TButton",
                       command=lambda widget=content: self.copy(widget.get("1.0", "end-1c"))).pack(side="right")
            self.prompt_text.append(content)
        self.parameter_text = self.scrolled_text(params_tab, 6)
        self.raw_type = tk.StringVar(self.root)
        selector = ttk.Frame(raw_tab)
        selector.pack(fill="x", pady=(0, 5))
        self.raw_choice = ttk.Combobox(selector, textvariable=self.raw_type, state="disabled", width=15)
        self.raw_choice.pack(side="left", fill="x", expand=True)
        self.raw_choice.bind("<<ComboboxSelected>>", lambda _: self.show_raw())
        ttk.Button(selector, text="复制", style="Tool.TButton",
                   command=lambda: self.copy(self.raw_text.get("1.0", "end-1c"))).pack(side="right", padx=(4, 0))
        self.raw_text = self.scrolled_text(raw_tab, 6)

    def resize_prompts(self, change):
        self.prompt_size = max(8, min(24, self.prompt_size + change))
        for widget in (*self.prompt_text, self.parameter_text, self.raw_text):
            widget.configure(font=(FONT, self.prompt_size))

    def scrolled_text(self, parent, height):
        box = ttk.Frame(parent)
        box.pack(fill="both", expand=True)
        widget = text_box(box, self.p, height)
        bar = ttk.Scrollbar(box, orient="vertical", command=widget.yview)
        widget.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        widget.pack(side="left", fill="both", expand=True)
        return widget

    def apply_theme(self):
        p = self.p = setup_style(self.root, self.settings.theme)
        self.theme_button.configure(text="白色主题" if self.settings.theme == "dark" else "黑色主题")
        for widget, bg, fg in self.themed_labels:
            widget.configure(background=p[bg], foreground=p[fg])
        for widget in (*self.prompt_text, self.parameter_text, self.raw_text):
            widget.configure(background=p["field"], foreground=p["text"], highlightbackground=p["line"],
                             highlightcolor=p["accent"], selectbackground=p["selection"], selectforeground=p["selection_text"])
        self.preview.configure(background=p["panel"])
        self.category_canvas.configure(background=p["panel"])
        self.category_settings.paint_edge()
        for panel in (self.sidebar, self.preview_panel, self.metadata_panel):
            panel.set_palette(p)
        if self.titlebar:
            self.titlebar.set_palette(p)
            self.root.configure(highlightbackground=p["chrome_line"], highlightcolor=p["chrome_line"])
        self.folder_grid.set_palette(p)
        self.gallery.set_palette(p)
        if self.editor:
            self.editor.set_palette(p)
        if self.tag_editor:
            self.tag_editor.set_palette(p)
        self.schedule_preview()
        self.root.after_idle(lambda: window_style(self.root, self.p))

    def toggle_theme(self):
        self.end_theme()
        self.end_transition()
        root = self.root
        origin = (self.theme_button.winfo_rootx() + self.theme_button.winfo_width() // 2,
                  self.theme_button.winfo_rooty() + self.theme_button.winfo_height() // 2)
        if os.name == "nt" and motion.system_motion_enabled() and root.winfo_viewable():
            try:
                picture = window_bitmap(root)
                x, y, _, _ = self.motion_bounds = self.window_bounds()
                self.theme_cover = MotionLayer(root, *picture.size)
                self.theme_cover.show(picture, x, y)
            except (OSError, ValueError, tk.TclError):
                self.end_theme()

        self.settings.theme = "light" if self.settings.theme == "dark" else "dark"
        self.apply_theme()
        if self.theme_cover is not None:
            cx, cy = origin[0] - x, origin[1] - y
            reach = math.ceil(math.hypot(max(cx, picture.width - cx), max(cy, picture.height - cy)))

            def reveal(value, _raw):
                try:
                    self.theme_cover.reveal_circle(cx, cy, max(1, round(reach * value)))
                except OSError:
                    self.end_theme()

            # Let the widgets paint the new palette while the old frame still covers them.
            def start():
                if self.theme_job is animation:
                    animation.start()

            animation = motion.Animation(root, .90, reveal, easing=motion.ease_in_out,
                                         fps=30, finished=self.end_theme)
            self.theme_job = animation
            root.after_idle(start)
        self.save_settings()

    def end_theme(self):
        if self.theme_job is not None:
            self.theme_job.cancel()
            self.theme_job = None
        if self.theme_cover is not None:
            self.theme_cover.close()
            self.theme_cover = None

    def window_bounds(self):
        root = self.root
        return root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height()

    def window_motion_changed(self, event):
        if event.widget is not self.root:
            return
        if self.theme_cover is not None or self.flight_cover is not None:
            if event.type == tk.EventType.Unmap or self.motion_bounds != self.window_bounds():
                self.end_theme()
                self.end_transition()
        if event.type != tk.EventType.Unmap:
            self.sync_maximized()

    def save_settings(self):
        try:
            self.settings.save()
        except OSError as error:
            messagebox.showerror("设置无法保存", str(error), parent=self.root)

    def add_root(self):
        path = filedialog.askdirectory(parent=self.root, title="添加图片根目录", mustexist=True)
        if path and normalized(path) not in {normalized(item) for item in self.settings.roots}:
            self.settings.roots.append(str(Path(path)))
            self.filter_category(("all", ""))
            self.save_settings()
            self.refresh()

    def manage_roots(self):
        window = tk.Toplevel(self.root)
        window.title("管理根目录")
        window.geometry("650x325")
        window.transient(self.root)
        window.grab_set()
        frame = ttk.Frame(window, padding=15)
        frame.pack(fill="both", expand=True)
        listing = self.root_listing = self.listbox(frame, 9)
        for path in self.settings.roots:
            listing.insert("end", path)
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(10, 0))

        def remove():
            chosen = listing.curselection()
            if chosen:
                index = chosen[0]
                self.settings.roots.remove(listing.get(index))
                listing.delete(index)
                self.save_settings()
                self.refresh()

        def context(event):
            if not listing.size():
                return
            index = listing.nearest(event.y)
            box = listing.bbox(index)
            if not box or not box[1] <= event.y < box[1] + box[3]:
                return
            listing.selection_clear(0, "end")
            listing.selection_set(index)
            path = listing.get(index)
            menu = self.popup()
            menu.add_command(label="从图库移除", command=remove)
            menu.add_separator()
            menu.add_command(label="删除文件夹…", command=lambda: self.delete_folder(path, window),
                             state="normal" if normalized(path) in self.library.folders else "disabled")
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

        listing.bind("<Button-3>", context)
        ttk.Button(controls, text="从图库移除所选目录", command=remove).pack(side="left")
        ttk.Button(controls, text="关闭", command=window.destroy).pack(side="right")

    def listbox(self, parent, height, mode="browse"):
        p = self.p
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        listing = tk.Listbox(frame, height=height, selectmode=mode, bg=p["field"], fg=p["text"],
                             selectbackground=p["selection"], selectforeground=p["selection_text"],
                             borderwidth=0, highlightthickness=1, highlightbackground=p["line"],
                             exportselection=False, font=(FONT, 10))
        y = ttk.Scrollbar(frame, orient="vertical", command=listing.yview)
        x = ttk.Scrollbar(frame, orient="horizontal", command=listing.xview)
        listing.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        x.pack(side="bottom", fill="x")
        y.pack(side="right", fill="y")
        listing.pack(side="left", fill="both", expand=True)
        return listing

    def refresh(self, *_):
        if self.scanning or self.moving or self.deleting:
            self.rescan = True
            return
        self.scanning = True
        self.status.set("正在扫描图片目录…" if self.settings.roots else "请选择图片根目录")
        self.refresh_button.configure(state="disabled")
        roots = tuple(self.settings.roots)
        covers = dict(self.settings.covers)

        def read_library():
            library = scan(roots)
            return library, *group_folders(library, roots, covers)

        self.submit(read_library, lambda result, error: self.scanned(result, error, covers))
        if not self.library.images:
            self.apply_filter()

    def scanned(self, result, error, covers):
        self.scanning = False
        self.refresh_button.configure(state="normal")
        if error:
            self.status.set(f"扫描失败：{error}")
        else:
            library, self.folders, self.photos_by_folder = result
            self.library = library
            if covers != self.settings.covers:
                # Covers can be changed while a scan is in progress.
                for index, folder in enumerate(self.folders):
                    key = normalized(folder.path)
                    current_cover = self.settings.covers.get(key)
                    if current_cover != covers.get(key):
                        photo = folder_cover_photo(self.photos_by_folder[key], current_cover)
                        self.folders[index] = replace(folder, cover=photo)
            self.folder_dates = {normalized(folder.path): folder.modified for folder in self.folders}
            current_source = self.material_paths.get(self.material_folder.get(), self.folder)
            counts = Counter(f.path.name.casefold() for f in self.folders)
            self.material_labels = {normalized(f.path): (f.path.name or str(f.path))
                                    if counts[f.path.name.casefold()] == 1 else str(f.path) for f in self.folders}
            self.material_paths = {label: path for path, label in self.material_labels.items()}
            self.material_choice.configure(values=list(self.material_paths))
            if self.editor:
                self.material_folder.set(self.material_labels.get(current_source, ""))
            self.rebuild_categories()
            if self.folder is not None and self.folder not in self.photos_by_folder and not (self.editor or self.tag_editor):
                self.show_home()
            else:
                self.apply_filter(stay=True)
            visible = sum(bool(photos) for photos in self.photos_by_folder.values())
            unit = "张图片" if all(photo.is_image for photo in library.images) else "个媒体文件"
            text = f"{len(library.images):,} {unit}  ·  {visible:,} 个文件夹"
            if library.skipped:
                text += f"  ·  {len(library.skipped)} 项无法读取"
            if not self.settings.roots:
                text = "请选择图片根目录"
            self.status.set(text)
        if self.rescan:
            self.rescan = False
            self.refresh()

    def rebuild_categories(self):
        self.category_settings.cancel_drag()
        for button in self.category_buttons.values():
            button.destroy()
        self.category_buttons.clear()
        available = {key for key, photos in self.photos_by_folder.items() if photos}
        entries = [(("all", ""), "全部文件夹", len(available))]
        assigned = set()
        for name in self.settings.category_names(self.folder_dates):
            members = self.settings.categories[name]
            visible = available.intersection(members)
            assigned.update(visible)
            entries.append((("category", name), name, len(visible)))
        entries.append((("uncategorized", ""), "未分类", len(available - assigned)))
        for key, title, count in entries:
            prefix = "⠿  " if self.category_settings.editing and key[0] == "category" else ""
            suffix = f"   {count}"
            button = ttk.Button(self.category_items, text=f"{prefix}{title}{suffix}",
                                command=lambda item=key: self.filter_category(item))
            button.bindtags(("AlbumWheel", *button.bindtags()))
            button.pack(fill="x", pady=2)
            button.bind("<Configure>", lambda event, p=prefix, t=title, s=suffix: event.widget.configure(
                text=self.category_settings.fit_row(event.width, p, t, s)))
            button.bind("<MouseWheel>", self.category_scroll)
            if key[0] == "category":
                self.category_settings.bind_row(button, key[1])
            self.category_buttons[key] = button
        if self.category_filter not in self.category_buttons:
            self.category_filter = ("all", "")
        self.highlight_category()

    def category_scroll(self, event):
        self.category_canvas.yview_scroll(-round(event.delta / 120) * 3, "units")
        return "break"

    def highlight_category(self):
        for key, button in self.category_buttons.items():
            targeted = key == ("category", self.category_settings.target)
            lifted = self.category_settings.ghost is not None and key == ("category", self.category_settings.drag[0])
            style = "Lifted.Category.TButton" if lifted else "Accent.TButton" if targeted else (
                "Current.TButton" if key == self.category_filter else "Category.TButton")
            button.configure(style=style)
        self.category_settings.remove.configure(state="normal" if self.category_filter[0] == "category" else "disabled")

    def filter_category(self, category):
        self.category_filter = category
        self.highlight_category()
        self.apply_filter(keep=False)

    def choose_cover(self, folder):
        filename = filedialog.askopenfilename(parent=self.root, title="选择此文件夹中的封面文件",
                                              initialdir=folder, filetypes=[("媒体文件", " ".join("*"+ext for ext in sorted(MEDIA_EXTENSIONS)))])
        if filename:
            self.set_cover(folder, Path(filename))

    def set_cover(self, folder, path=None):
        key = normalized(folder)
        photos = self.photos_by_folder.get(key, [])
        if path is None:
            self.settings.covers.pop(key, None)
            cover = folder_cover_photo(photos)
        else:
            cover = next((photo for photo in photos if photo.path == path), None)
            if not cover or not path.is_file():
                messagebox.showerror("无法设置封面", "请选择当前图集中仍然存在的媒体文件。", parent=self.root)
                return
            self.settings.covers[key] = cover.path.name
        self.folders = [replace(item, cover=cover) if normalized(item.path) == key else item for item in self.folders]
        self.save_settings()
        if self.folder is None:
            self.apply_filter(stay=True)
        self.status.set(f"文件夹封面已更新 · {cover.path.name}" if cover else "已恢复默认封面")

    def folder_menu(self, event, path):
        menu = self.popup()
        menu.add_command(label="进入文件夹", command=lambda: self.open_folder(path))
        items = self.photos_by_folder.get(normalized(path), ())
        if items:
            menu.add_command(label="选择封面…", command=lambda: self.choose_cover(path))
        if any(photo.is_image for photo in items):
            menu.add_command(label="标签编辑器…", command=lambda: self.open_tags(path))
        if normalized(path) in self.settings.covers:
            menu.add_command(label="恢复默认封面", command=lambda: self.set_cover(path))
        if self.category_filter[0] == "category":
            menu.add_command(label="从此分类移除所选文件夹", command=self.remove_membership)
        menu.add_command(label="在资源管理器中打开", command=lambda: self.system_open(path))
        menu.add_separator()
        menu.add_command(label="删除文件夹…", command=lambda: self.delete_folder(path))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def open_folder(self, path):
        key = normalized(path)
        if key not in self.photos_by_folder:
            return
        self.end_theme()
        self.end_transition()
        animate = motion.system_motion_enabled() and self.home.winfo_ismapped()
        self.folder_grid.stop_glide()
        origin = self.folder_grid.cover_origin(path, self.pages) if animate else None
        self.home_search = self.query.get()
        self.folder = key
        self.folder_title.set(path.name or str(path))
        self.folder_path.set(str(path))
        self.home.pack_forget()
        self.detail.pack(fill="both", expand=True)
        self.footer_hint.configure(text="Ctrl 多选  ·  Shift 连选")
        self.query.set("")
        self.sort.set("文件名 A–Z")
        self.apply_filter(keep=False)
        self.detail.update_idletasks()
        self.position_detail()
        if origin:
            self.detail.update_idletasks()
            cover, start, fallback = origin
            source = self.folder_grid.cover_sources.get(cover) or fallback
            if source:
                pixels, original_size = source
                self.fly_picture(pixels, start, self._preview_rect(original_size), entering=True, cover=cover)
        self.root.after_idle(self.gallery.canvas.focus_set)

    def end_transition(self):
        if self.transition_job is not None:
            self.transition_job.cancel()
            self.transition_job = None
        if self.flight_cover is not None:
            self.flight_cover.close()
            self.flight_cover = None
        self.flight_frame = None
        self.preview.itemconfigure(self.preview_bitmap, state="normal")
        self.preview.itemconfigure(self.preview_hint, state="normal")

    def fly_picture(self, pixels, start, target, *, entering=False, cover=None):
        """Move a single image between the card and the real preview rectangle."""
        if min(start[2:] + target[2:]) < 4:
            return
        page_x, page_y = self.pages.winfo_rootx(), self.pages.winfo_rooty()
        page_width, page_height = self.pages.winfo_width(), self.pages.winfo_height()
        try:
            self.motion_bounds = self.window_bounds()
            self.flight_cover = MotionLayer(self.root, max(start[2], target[2]), max(start[3], target[3]))
        except (OSError, ValueError, tk.TclError):
            return

        def paint(value, _raw):
            rect = tuple(round(side) for side in motion.tween(start, target, value))
            x, y, width, height = rect
            tile = ImageOps.fit(pixels, (width, height), Image.Resampling.BILINEAR)
            left, top = max(0, x), max(0, y)
            right, bottom = min(page_width, x + width), min(page_height, y + height)
            if right <= left or bottom <= top:
                self.end_transition()
                return
            if (left, top, right, bottom) != (x, y, x + width, y + height):
                tile = tile.crop((left - x, top - y, right - x, bottom - y))
                rect = left, top, *tile.size
            try:
                self.flight_cover.show(tile, page_x + left, page_y + top)
            except OSError:
                self.end_transition()
                return
            self.flight_frame = tile, rect

        def finished():
            if (entering and self.flight_frame and self.selected_photo == cover
                    and self.preview_tk is None and not self.preview_error):
                tile, (x, y, _, _) = self.flight_frame
                view = self.preview
                self.preview_poster = ImageTk.PhotoImage(tile, master=view)
                view.itemconfigure(self.preview_bitmap, image=self.preview_poster)
                view.coords(self.preview_bitmap, page_x + x - view.winfo_rootx(),
                            page_y + y - view.winfo_rooty())
                view.itemconfigure(self.preview_hint, text="")
            self.end_transition()

        if entering:
            self.preview.itemconfigure(self.preview_bitmap, state="hidden")
            self.preview.itemconfigure(self.preview_hint, state="hidden")
        self.transition_job = motion.Animation(self.root, .84, paint, easing=motion.ease_in_out,
                                               fps=30, finished=finished)
        self.transition_job.start()

    def preview_flight_source(self):
        """Read the bitmap and position the user sees, including a zoomed or panned crop."""
        if self.flight_frame is not None:
            return self.flight_frame
        frame = self.preview_tk or self.preview_poster
        if frame is None:
            return None
        view = self.preview
        x, y = (round(coordinate) for coordinate in view.coords(self.preview_bitmap))
        left, top = max(0, x), max(0, y)
        right = min(view.winfo_width(), x + frame.width())
        bottom = min(view.winfo_height(), y + frame.height())
        if right <= left or bottom <= top:
            return None
        tile = ImageTk.getimage(frame).crop((left - x, top - y, right - x, bottom - y))
        pixels = Image.new("RGB", tile.size, self.p["preview"])
        pixels.paste(tile, (0, 0), tile)
        return pixels, (left + view.winfo_rootx() - self.pages.winfo_rootx(),
                        top + view.winfo_rooty() - self.pages.winfo_rooty(), *pixels.size)

    def _preview_rect(self, size=None):
        """Where the preview's image will sit inside the preview canvas, in pages space."""
        view = self.preview
        width, height = view.winfo_width(), view.winfo_height()
        left = view.winfo_rootx() - self.pages.winfo_rootx()
        top = view.winfo_rooty() - self.pages.winfo_rooty()
        if not size:
            image = self.preview_image
            size = image.size if image is not None else None
        if not size or not size[0] or not size[1]:
            return left, top, max(1, width), max(1, height)
        scale = min(1, max(1, width - 12) / size[0], max(1, height - 12) / size[1])
        fit = max(1, round(size[0] * scale)), max(1, round(size[1] * scale))
        return left + (width - fit[0]) // 2, top + (height - fit[1]) // 2, fit[0], fit[1]

    def position_detail(self):
        if self.editor or self.folder is None or not self.detail.winfo_ismapped():
            return
        width, height = self.detail_pane.winfo_width(), self.left_pane.winfo_height()
        if width < 100 or height < 100:
            return
        split_x, split_y = self.detail_sashes or (round(width * 0.63), round(height * 0.55))
        self.detail_pane.sashpos(0, min(width - 250, max(385, split_x)))
        self.left_pane.sashpos(0, min(height - 205, max(125, split_y)))

    def show_home(self):
        self.stop_gif()
        self.end_theme()
        leaving = self.folder is not None and self.detail.winfo_ismapped()
        animate = leaving and motion.system_motion_enabled() and not self.editor
        path = self.library.folders.get(self.folder) if leaving else None
        source = self.preview_flight_source() if animate and path is not None else None
        self.end_transition()
        if leaving:
            self.detail_sashes = self.detail_pane.sashpos(0), self.left_pane.sashpos(0)
        self.folder = None
        self.detail.pack_forget()
        self.gallery.set_items([], "", keep=False)
        self.home.pack(fill="both", expand=True)
        self.footer_hint.configure(text="")
        self.query.set(self.home_search)
        self.apply_filter(stay=True)
        self.folder_grid.canvas.focus_set()
        if source:
            self.home.update_idletasks()
            origin = self.folder_grid.cover_origin(path, self.pages, reveal=True)
            if origin:
                self.fly_picture(*source, origin[1])

    def remove_membership(self):
        kind, name = self.category_filter
        if kind == "category":
            selected = set(map(normalized, self.folder_grid.paths()))
            self.settings.categories[name] = [p for p in self.settings.categories[name] if p not in selected]
            self.category_changed(name)

    def category_changed(self, name=None):
        if name is not None:
            self.settings.category_dates[name] = time.time_ns()
        self.save_settings()
        self.rebuild_categories()
        self.apply_filter()

    def sort_folders(self, _=None):
        self.settings.folder_sort = self.folder_sort.get()
        self.save_settings()
        self.apply_filter()

    def delete_folder(self, path, parent=None):
        parent = parent or self.root
        if self.deleting or self.moving or normalized(path) not in self.library.folders:
            return
        roots = tuple(self.settings.roots)
        try:
            target = checked_folder(path, roots)
            info = target.lstat()
        except (OSError, ValueError) as error:
            messagebox.showerror("无法删除文件夹", str(error), parent=parent)
            return
        if not messagebox.askyesno("删除文件夹", f"删除磁盘上的文件夹及其全部内容？\n\n{target}",
                                   default="no", icon="warning", parent=parent):
            return
        if not messagebox.askyesno("再次确认删除", f"{target}\n\n包含子文件夹和非图片文件。Windows 将优先使用回收站。确定继续？",
                                   default="no", icon="warning", parent=parent):
            return
        self.deleting = True
        self.status.set(f"正在删除 {target.name}…")
        owner = window_handle(parent)
        self.submit(lambda: recycle_folder(target, roots, (info.st_dev, info.st_ino), owner),
                    lambda deleted, error: self.deleted_folder(target, deleted, error))

    def deleted_folder(self, target, deleted, error):
        self.deleting = False
        if error:
            messagebox.showerror("删除文件夹失败", str(error), parent=self.root)
        if deleted:
            self.settings.covers = {k:v for k,v in self.settings.covers.items() if not within(k, target)}
            self.settings.roots = [root for root in self.settings.roots if not within(root, target)]
            if self.root_listing and self.root_listing.winfo_exists():
                self.root_listing.delete(0, "end")
                if self.settings.roots:
                    self.root_listing.insert("end", *self.settings.roots)
            for name, paths in self.settings.categories.items():
                retained = [path for path in paths if not within(path, target)]
                if len(retained) != len(paths):
                    self.settings.categories[name] = retained
                    self.settings.category_dates[name] = time.time_ns()
            self.save_settings()
        self.refresh()

    def queue_filter(self, *_):
        if self.filter_job:
            self.root.after_cancel(self.filter_job)
        self.filter_job = self.root.after_idle(self.run_filter)

    def run_filter(self):
        self.filter_job = None
        self.apply_filter()

    def apply_filter(self, keep=True, stay=False):
        if self.filter_job is not None:
            self.root.after_cancel(self.filter_job)
            self.filter_job = None
        terms = self.query.get().strip().casefold().split()
        if self.folder is not None:
            editable = any(photo.is_image for photo in self.photos_by_folder.get(self.folder, ()))
            self.tag_button.configure(state="normal" if editable else "disabled")
            matches = [photo for photo in self.photos_by_folder.get(self.material_paths.get(self.material_folder.get()) if self.editor else self.folder, ())
                       if all(term in photo.path.name.casefold() for term in terms)]
            sorting = self.sort.get()
            if sorting != "文件名 A–Z":
                matches.sort(key=lambda photo: (photo.modified, str(photo.path)), reverse=sorting.endswith("↓"))
            unit = "张图片" if all(photo.is_image for photo in matches) else "个媒体文件"
            self.image_count.set(f"{len(matches):,} {unit}")
            empty = "未找到匹配文件" if terms else "这个文件夹没有媒体文件"
            self.gallery.set_items(matches, empty, keep=keep, stay=stay, choose_first=True)
            return

        kind, name = self.category_filter
        assigned = set()
        if kind == "category":
            assigned = set(self.settings.categories[name])
        elif kind == "uncategorized":
            assigned = {folder for members in self.settings.categories.values() for folder in members}
        matches = []
        for folder in self.folders:
            if not folder.count:
                continue
            path = normalized(folder.path)
            if kind == "category" and path not in assigned:
                continue
            if kind == "uncategorized" and path in assigned:
                continue
            if all(term in str(folder.path).casefold() for term in terms):
                matches.append(folder)
        order = self.settings.folder_sort
        matches.sort(key=lambda item: (alphabetic_key(item.path.name), str(item.path).casefold()),
                     reverse=order == "名称 Z–A")
        if order in ("最近修改", "最早修改"):
            matches.sort(key=lambda item: item.modified, reverse=order == "最近修改")
        title = {"all": "全部文件夹", "category": name, "uncategorized": "未分类"}[kind]
        self.heading.set(title)
        count = sum(folder.count for folder in matches)
        self.count.set(f"{len(matches):,} 个文件夹  ·  {count:,} 项")
        if not self.settings.roots:
            empty = "添加图片目录\n选择根目录后，这里会显示各文件夹的首图。"
        elif self.scanning and not self.library.images:
            empty = "正在扫描文件夹"
        else:
            empty = "未找到匹配文件夹" if terms else "暂无包含媒体文件的文件夹"
        groups = []
        if kind == "all" and self.settings.categories and self.library.images:
            names = self.settings.category_names(self.folder_dates)
            by_path = {normalized(folder.path): folder for folder in matches}
            assigned = set()
            ordered = []
            rank = {path: index for index, path in enumerate(by_path)}
            for category in names:
                paths = set(self.settings.categories[category]).intersection(by_path)
                assigned.update(paths)
                if paths or not terms:
                    groups.append((category, len(paths)))
                    ordered.extend(by_path[path] for path in sorted(paths, key=rank.__getitem__))
            unassigned = [folder for path, folder in by_path.items() if path not in assigned]
            if unassigned or not terms:
                groups.append(("未分类", len(unassigned)))
                ordered.extend(unassigned)
            matches = ordered
        self.folder_grid.set_items(matches, empty, keep=keep, stay=stay, groups=groups)

    def copy(self, text):
        if text and not text.startswith("未找到"):
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.status.set("已复制")

    def select_photo(self, photo, number):
        self.selection.set(f"已选 {number:,} 项" if number else "")
        self.move_button.configure(state="normal" if number and not self.moving else "disabled")
        editable = any(self.gallery.photos[i].is_image for i in self.gallery.selected)
        self.edit_button.configure(state="normal" if editable and not self.loading_editor else "disabled")
        self.open_button.configure(state="normal" if photo else "disabled")
        if self.editor or self.selected_photo == photo:
            return
        if self.transition_job is not None:
            self.end_transition()
        self.stop_gif()
        self.selected_photo = photo
        kind = photo.kind if photo else "image"
        self.open_button.configure(text={"video": "播放视频", "audio": "播放音频"}.get(kind, "查看原图"))
        if kind == "gif":
            self.gif_button.pack(side="right", before=self.fit_view)
        else:
            self.gif_button.pack_forget()
        self.preview_tk = self.preview_poster = None
        self.preview.itemconfigure(self.preview_bitmap, image="")
        self.reset_preview()
        self.preview_image = self.metadata = None
        self.preview_error = False
        self.photo_name.set(photo.path.name if photo else "未选择图片")
        self.photo_info.set(photo.path.parent.name if photo else "")
        self.schedule_preview()
        self.update_metadata()
        if photo:
            self.preview_requests["next"] = photo
            if "running" not in self.preview_requests:
                self.start_inspecting()

    def start_inspecting(self):
        photo = self.preview_requests.pop("next", None)
        if photo is None or photo != self.selected_photo:
            return
        self.preview_requests["running"] = photo

        def read():
            if not photo.is_image:
                return load_preview(photo.path, (850, 620)), None
            with Image.open(photo.path) as image:
                info = read_generation(image)
                return make_preview(image, (max(image.size),)*2), info

        self.submit(read, lambda result, error: self.inspected(photo, result, error))

    def inspected(self, photo, result, error):
        self.preview_requests.pop("running", None)
        if photo == self.selected_photo:
            if error:
                self.preview_error = True
                self.preview_poster = None
                self.preview.itemconfigure(self.preview_bitmap, image="")
                self.photo_info.set("无法读取图片")
                self.status.set(str(error))
                self.schedule_preview()
            else:
                self.preview_image, self.metadata = result
                suffix = photo.path.suffix.lstrip(".").upper()
                if self.metadata:
                    w, h = self.metadata.size
                    self.photo_info.set(f"{w} × {h}  ·  {self.metadata.source or suffix}")
                else:
                    kind = "视频" if photo.kind == "video" else "音频"
                    self.photo_info.set(f"{kind}  ·  {suffix}")
                self.schedule_preview()
                self.update_metadata()
        self.start_inspecting()

    def reset_preview(self):
        self.viewer.reset()
        self.preview_scale_label.set("适合")
        self.schedule_preview()

    def toggle_gif(self):
        if self.gif_playback:
            self.stop_gif()
        elif self.selected_photo and self.selected_photo.kind == "gif":
            self.reset_preview()
            self.gif_playback = GifPlayback(self.selected_photo.path)
            self.gif_button.configure(text="停止 GIF")
            motion._hold_precise_timer()
            self.next_gif_frame(self.gif_playback)

    def stop_gif(self):
        player = self.gif_playback
        if player is None:
            return
        self.gif_playback = None
        motion._release_precise_timer()
        if player.job is not None:
            self.root.after_cancel(player.job)
        if not player.pending:
            player.close()
        self.gif_button.configure(text="播放 GIF")
        self.preview_rendered = None
        self.schedule_preview()

    def next_gif_frame(self, player):
        player.job = None
        if self.gif_playback is not player or not self.preview.winfo_ismapped():
            self.stop_gif()
            return
        width, height = self.preview.winfo_width(), self.preview.winfo_height()
        player.pending = True
        started = time.perf_counter()

        def ready(result, error):
            player.pending = False
            if self.gif_playback is not player:
                player.close()
                return
            if error:
                self.stop_gif()
                self.status.set(f"GIF 播放失败 · {error}")
                return
            pixels, duration = result
            self.preview_tk = ImageTk.PhotoImage(pixels, master=self.preview)
            self.preview.itemconfigure(self.preview_bitmap, image=self.preview_tk)
            self.preview.coords(self.preview_bitmap, (width - pixels.width) / 2, (height - pixels.height) / 2)
            self.preview.itemconfigure(self.preview_hint, text="")
            spent = round((time.perf_counter() - started) * 1000)
            player.job = self.root.after(max(5, duration - spent), lambda: self.next_gif_frame(player))

        self.submit(lambda: player.frame((max(1, width), max(1, height))), ready)

    def zoom_preview(self, e):
        self.stop_gif()
        if self.preview_image:
            self.viewer.zoom(self.preview_image, self.preview.winfo_width(), self.preview.winfo_height(),
                             e.x, e.y, e.delta)
            self.preview_scale_label.set(f"{self.viewer.scale:.0%} · 适合")
            self.schedule_preview()
        return "break"

    def pan_preview(self, e, start):
        if self.preview_image:
            action = self.viewer.start_pan if start else self.viewer.pan
            action(self.preview_image, self.preview.winfo_width(), self.preview.winfo_height(), e.x,e.y)
            if not start:
                self.schedule_preview()

    def step_photo(self, delta):
        """Move the selection to the neighbouring picture and keep it on screen."""
        photos = self.gallery.photos
        if not photos or self.editor:
            return "break"
        try:
            index = photos.index(self.selected_photo)
        except ValueError:
            index = self.gallery.current if self.gallery.current is not None else -delta
        target = index + delta
        if not 0 <= target < len(photos):
            return "break"
        self.gallery.set_selection(target)
        self.gallery.ensure_visible(target)
        return "break"

    def draw_preview_steps(self, width, height):
        """Chevrons on the preview edges; only where a picture actually exists."""
        canvas = self.preview
        photos = self.gallery.photos
        index = self.gallery.current
        visible = (not self.editor and index is not None and photos[index] == self.selected_photo
                   and len(photos) >= 2 and width >= 240 and height >= 150)
        previous, following = (index > 0, index < len(photos) - 1) if visible else (False, False)
        layout = width, height, self.p["theme"], previous, following
        if layout == self.preview_step_layout:
            return
        self.preview_step_layout = layout
        canvas.delete("step")
        if not (previous or following):
            return
        fill = blend(self.p["panel"], self.p["text"], .07)
        line = blend(self.p["panel"], self.p["text"], .16)
        middle = height / 2
        for name, show, tip, x in (("prev", previous, -5, 30), ("next", following, 5, width - 30)):
            if not show:
                continue
            round_shape(canvas, x - 20, middle - 30, x + 20, middle + 30, 20,
                        fill=fill, outline=line, tags=("step", name))
            canvas.create_line(x - tip, middle - 15, x + tip, middle, x - tip, middle + 15,
                               fill=self.p["text"], width=2, capstyle="round",
                               joinstyle="round", tags=("step", name))
        canvas.tag_raise("step")

    def schedule_preview(self):
        if self.preview_job is None:
            self.preview_job = self.root.after(20, self.draw_preview)

    def draw_preview(self):
        self.preview_job = None
        if not self.preview.winfo_ismapped():
            return
        w, h = self.preview.winfo_width(), self.preview.winfo_height()
        if w <= 1 or h <= 1:
            return
        image = self.preview_image
        backdrop = w, h, self.p["preview"]
        if backdrop != self.preview_backdrop:
            self.preview.delete("backdrop")
            background = round_shape(self.preview, 0, 0, w, h, 12, fill=self.p["preview"], outline="", tags="backdrop")
            self.preview.tag_lower(background)
            self.preview.coords(self.preview_hint, w / 2, h / 2)
            self.preview.itemconfigure(self.preview_hint, fill=self.p["muted"])
            self.preview_backdrop = backdrop
        if self.gif_playback:
            self.draw_preview_steps(w, h)
            return
        if self.preview_source is not image:
            if self.preview_poster is None:
                self.preview.itemconfigure(self.preview_bitmap, image="")
            self.preview_tk = self.preview_rendered = None
            self.preview_source = image
        self.draw_preview_steps(w, h)
        if image is None:
            text = "选择图片预览" if not self.selected_photo else ("无法预览" if self.preview_error else "正在读取预览…")
            self.preview.itemconfigure(self.preview_hint, text="" if self.preview_poster and not self.preview_error else text)
            return
        self.preview.itemconfigure(self.preview_hint, text="")
        crop, size, position = self.viewer.tile(image,w,h)
        key = id(image), crop, size, position, self.dragging_sash
        if key == self.preview_rendered or self.preview_rendering is not None:
            return
        self.preview_rendering = key
        quality = Image.Resampling.BILINEAR if self.dragging_sash else Image.Resampling.LANCZOS

        def ready(pixels, error):
            self.preview_rendering = None
            if image is self.preview_image and self.preview.winfo_ismapped() and self.gif_playback is None:
                self.preview_rendered = key
                if not error:
                    frame = ImageTk.PhotoImage(pixels, master=self.preview)
                    self.preview.itemconfigure(self.preview_bitmap, image=frame)
                    self.preview.coords(self.preview_bitmap, *position)
                    self.preview_poster = None
                    self.preview_tk = frame
                    self.preview_source = image
            self.schedule_preview()

        self.submit(lambda: image.resize(size, quality, box=crop, reducing_gap=2), ready)

    def update_metadata(self):
        info = self.metadata
        if info and info.stages:
            values = [f"{i + 1}. {stage.title}" for i, stage in enumerate(info.stages)]
            self.stages.configure(state="readonly", values=values)
            self.stages.current(0)
        else:
            self.stages.configure(state="disabled", values=())
            self.stage_var.set("")
        if info and info.raw:
            self.raw_choice.configure(state="readonly", values=list(info.raw))
            self.raw_choice.current(0)
        else:
            self.raw_choice.configure(state="disabled", values=())
            self.raw_type.set("")
        self.show_stage()
        if self.tabs.index("current") == 2:
            self.show_raw()

    def show_stage(self):
        index = self.stages.current()
        if self.metadata and index >= 0:
            stage = self.metadata.stages[index]
            summary = [f"{key}  {stage.params[key]}" for key in ("种子", "采样器") if key in stage.params]
            self.stage_summary.set("   ·   ".join(summary))
            for i, (widget, prompt) in enumerate(zip(self.prompt_text, (stage.positive, stage.negative))):
                value = "未找到对应的提示词文本" if prompt is None else (prompt or "（空提示词）")
                if i == 1 and stage.negative_unused:
                    value = "（此采样阶段未使用负面提示词）"
                replace_text(widget, value)
            params = "\n".join(f"{key}   {value}" for key, value in stage.params.items())
            notes = "\n\n".join(self.metadata.notes)
            replace_text(self.parameter_text, "\n\n".join(item for item in (params or "未找到采样参数", notes) if item))
        else:
            self.stage_summary.set("")
            for widget in self.prompt_text:
                replace_text(widget, "未找到生成提示词" if self.metadata else "")
            replace_text(self.parameter_text, "\n".join(self.metadata.notes) if self.metadata else "")

    def show_raw(self):
        replace_text(self.raw_text, self.metadata.raw.get(self.raw_type.get(), "") if self.metadata else "")

    def popup(self):
        p = self.p
        return tk.Menu(self.root, tearoff=False, background=p["panel"], foreground=p["text"],
                       activebackground=p["active"], activeforeground=p["text"])

    def gallery_menu(self, event, path):
        menu = self.popup()
        menu.add_command(label="设为文件夹封面", command=lambda: self.set_cover(path.parent, path))
        menu.add_command(label="移动所选文件…", command=self.move)
        if media_kind(path) in ("image", "gif"):
            menu.add_command(label="编辑所选图片", command=self.edit)
            menu.add_command(label="在标签编辑器中查看", command=lambda: self.open_tags(preferred=path))
        menu.add_separator()
        menu.add_command(label="打开所在文件夹", command=lambda: self.system_open(path.parent))
        menu.add_command(label="复制文件路径", command=lambda: self.copy(str(path)))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def drag_photos(self, paths, x, y, released):
        paths = tuple(path for path in paths if path.suffix.lower() in IMAGE_EXTENSIONS)
        editor = None
        if paths and self.editor and self.editor.canvas.winfo_ismapped():
            canvas = self.editor.canvas
            dx, dy = x - canvas.winfo_rootx(), y - canvas.winfo_rooty()
            if 0 <= dx < canvas.winfo_width() and 0 <= dy < canvas.winfo_height():
                editor = self.editor
        target = None if released else editor
        if target != self.drag_editor:
            if self.drag_editor and self.drag_editor.frame.winfo_exists():
                self.drag_editor.show_drop(0)
            self.drag_editor = target
        if target:
            target.show_drop(len(paths))
        if released and editor:
            point = editor.world(x - editor.canvas.winfo_rootx(), y - editor.canvas.winfo_rooty())
            editor.add_paths(paths, point)

    def system_open(self, path):
        try:
            os.startfile(path)
        except OSError as error:
            messagebox.showerror("无法打开", str(error), parent=self.root)

    def open_selected(self):
        if self.selected_photo:
            photo = self.selected_photo
            if photo.is_image:
                self.stop_gif()
                self.open_preview(photo.path)
            else:
                self.play_media(photo)

    def play_media(self, photo):
        self.stop_gif()
        executable = native_file("MediaPlayer.exe")
        if not executable.is_file():
            self.system_open(photo.path)
            return
        if self.media_process and self.media_process.poll() is None:
            self.media_process.terminate()
        try:
            self.media_process = subprocess.Popen([str(executable), str(photo.path), self.settings.theme, photo.kind])
        except OSError as error:
            messagebox.showerror("无法启动播放器", str(error), parent=self.root)

    def open_preview(self, path):
        window = tk.Toplevel(self.root)
        window.withdraw()
        window.title(path.name)
        window.geometry("1000x770")
        if os.name == "nt":
            window.caption = tk.StringVar(window, value=path.name)
            window.titlebar = TitleBar(window, window.caption, window.destroy,
                                       color=self.p["preview"], palette=self.p)
            window.configure(highlightthickness=1, highlightbackground=self.p["chrome_line"],
                             highlightcolor=self.p["chrome_line"])
        window.configure(background=self.p["preview"])
        bar = ttk.Frame(window, padding=(9, 5))
        bar.pack(fill="x")
        canvas = tk.Canvas(window, background=self.p["preview"], highlightthickness=0, cursor="fleur")
        canvas.pack(fill="both", expand=True)
        bitmap = canvas.create_image(0, 0, anchor="nw")
        view = Viewport()
        state = {"pixels": None, "image": None, "job": None, "busy": False, "shown": None,
                 "loading": False, "requested": None, "revision": 0, "step_layout": None}
        siblings = [photo.path for photo in self.gallery.photos if photo.is_image]
        if path not in siblings:
            siblings = [path]
        current = siblings.index(path)
        percent = tk.StringVar(window)
        ttk.Label(bar, textvariable=percent, style="Muted.TLabel").pack(side="left", padx=8)

        def schedule(_=None):
            if not state["job"] and window.winfo_exists():
                state["job"] = canvas.after(12, render)

        def render():
            state["job"] = None
            pixels = state["pixels"]
            if pixels is None or state["busy"]:
                return
            w,h = canvas.winfo_width(),canvas.winfo_height()
            crop,size,pos = view.tile(pixels,w,h)
            key = crop,size,pos
            if state["shown"] == key:
                return
            state["busy"] = True
            revision = state["revision"]
            percent.set(f"{view.geometry(pixels,w,h)[0]:.0%}")

            def ready(tile,error):
                if not window.winfo_exists():
                    return
                state["busy"] = False
                if revision == state["revision"]:
                    state["shown"] = key
                    if tile is not None:
                        frame = ImageTk.PhotoImage(tile, master=canvas)
                        canvas.itemconfigure(bitmap, image=frame)
                        canvas.coords(bitmap, *pos)
                        state["image"] = frame
                        steps()
                schedule()
            self.submit(lambda: pixels.resize(size, Image.Resampling.LANCZOS, box=crop, reducing_gap=2), ready)

        def show(index):
            nonlocal current
            current = index
            target = siblings[index]
            state["revision"] += 1
            state["pixels"] = None
            state["shown"] = None
            view.reset()
            percent.set("")
            canvas.itemconfigure(bitmap, image="")
            state["image"] = None
            steps()
            window.title(target.name)
            if getattr(window, "caption", None) is not None:
                window.caption.set(target.name)  # traced, so the title bar repaints
            state["requested"] = target
            load_next()

        def step(delta):
            target = current + delta
            if 0 <= target < len(siblings):
                show(target)
            return "break"

        def steps(_=None):
            width, height = canvas.winfo_width(), canvas.winfo_height()
            layout = width, height, self.p["theme"], current > 0, current + 1 < len(siblings)
            if layout == state["step_layout"]:
                return
            state["step_layout"] = layout
            canvas.delete("step")
            if width < 200 or height < 160:
                return
            p = self.p
            fill = blend(p["preview"], "#ffffff", .10)
            line = blend(p["preview"], "#ffffff", .22)
            middle = height / 2
            for name, delta, x in (("prev", -1, 30), ("next", 1, width - 30)):
                if not 0 <= current + delta < len(siblings):
                    continue
                round_shape(canvas, x - 20, middle - 30, x + 20, middle + 30, 20,
                            fill=fill, outline=line, tags=("step", name))
                tip = 5 if delta > 0 else -5
                canvas.create_line(x - tip, middle - 15, x + tip, middle, x - tip, middle + 15,
                                   fill="#f2f4f6", width=2, capstyle="round",
                                   joinstyle="round", tags=("step", name))
            canvas.tag_raise("step")

        def load_next():
            target = state["requested"]
            if target is None or state["loading"]:
                return
            state["requested"] = None
            state["loading"] = True
            selected = self.selected_photo
            shared = self.preview_image if selected is not None and selected.path == target else None

            def read():
                if shared is not None and max(shared.size) <= 100000:
                    info = target.stat()
                    if info.st_mtime_ns == selected.modified and info.st_size == selected.size:
                        return shared
                return load_preview(target, (100000, 100000))

            def loaded(pixels, error):
                if not window.winfo_exists():
                    return
                state["loading"] = False
                if target != siblings[current]:
                    load_next()
                    return
                state["requested"] = None
                if error:
                    messagebox.showerror("无法打开图片", str(error), parent=window)
                    window.destroy()
                else:
                    state["pixels"] = pixels
                    schedule()

            self.submit(read, loaded)

        def adjust(e, kind):
            pixels = state["pixels"]
            if pixels:
                args = (pixels,canvas.winfo_width(),canvas.winfo_height(),e.x,e.y)
                if kind == "wheel":
                    view.zoom(*args,e.delta)
                elif kind == "start":
                    view.start_pan(*args)
                else:
                    view.pan(*args)
                schedule()
            return "break"

        def toggle(_=None):
            actual = view.scale != 1
            view.reset()
            view.scale = 1 if actual else None
            schedule()

        for name, delta in (("prev", -1), ("next", 1)):
            canvas.tag_bind(name, "<Button-1>", lambda _e, d=delta: step(d))
            canvas.tag_bind(name, "<Enter>", lambda _e: canvas.configure(cursor="hand2"))
            canvas.tag_bind(name, "<Leave>", lambda _e: canvas.configure(cursor="fleur"))
        canvas.bind("<Configure>", schedule)
        canvas.bind("<Destroy>", lambda _: canvas.after_cancel(state["job"]) if state["job"] else None)
        canvas.bind("<MouseWheel>", lambda e: adjust(e,"wheel"))
        canvas.bind("<Double-Button-1>", toggle)
        canvas.bind("<ButtonPress-1>", lambda e: adjust(e,"start"))
        canvas.bind("<B1-Motion>", lambda e: adjust(e,"pan"))
        canvas.bind("<Configure>", steps, add="+")
        window.bind("<Escape>", lambda _: window.destroy())
        window.bind("<Left>", lambda _: step(-1))
        window.bind("<Right>", lambda _: step(1))
        ttk.Button(bar, text="原始尺寸 / 适合窗口", command=toggle).pack(side="left")
        ttk.Button(bar, text="打开所在文件夹", command=lambda: self.system_open(path.parent)).pack(side="right")
        window.update_idletasks()
        if os.name == "nt":
            window.titlebar.sync_frame()
        window.deiconify()
        show(current)
        return window

    def move(self):
        paths = self.gallery.paths()
        if not paths or self.moving or self.deleting or self.editor or self.tag_editor:
            return
        destination = filedialog.askdirectory(parent=self.root, title=f"选择 {len(paths)} 个文件的目标文件夹（可新建）",
                                              initialdir=str(paths[0].parent), mustexist=True)
        if not destination:
            return
        if not any(normalized(path.parent) != normalized(destination) for path in paths):
            self.status.set("选中的图片已在目标文件夹")
            return
        self.moving = True
        self.move_button.configure(state="disabled")
        self.status.set(f"正在移动 {len(paths):,} 个文件…")

        def work():
            moved, errors = [], []
            for path in paths:
                try:
                    target = move_photo(path, destination)
                    if target != path:
                        moved.append(target)
                except OSError as exc:
                    errors.append(f"{path.name}：{exc}")
            return moved, errors

        def finished(result, error):
            self.moving = False
            self.rescan = False
            if error:
                messagebox.showerror("移动失败", str(error), parent=self.root)
            else:
                moved, errors = result
                text = f"已移动 {len(moved)} 个文件至\n{destination}"
                if not any(within(destination, root) for root in self.settings.roots):
                    text += "\n该文件夹位于图库根目录之外。"
                if errors:
                    text += f"\n\n{len(errors)} 个文件移动失败\n" + "\n".join(errors[:6])
                    messagebox.showwarning("移动结果", text, parent=self.root)
                else:
                    messagebox.showinfo("移动完成", text, parent=self.root)
            self.refresh()

        self.submit(work, finished)

    def open_tags(self, folder=None, preferred=None):
        from tag_editor import TagEditor

        if self.loading_editor or self.editor or self.moving or self.deleting:
            return
        key = self.folder if folder is None else normalized(folder)
        photos = [photo for photo in self.photos_by_folder.get(key, ()) if photo.is_image]
        if not photos:
            return
        if self.tag_editor:
            if normalized(self.tag_editor.folder) == key:
                if preferred:
                    self.tag_editor.focus_photo(preferred, reveal=True)
                self.tag_editor.gallery.canvas.focus_set()
                return
            if not self.leave_tags():
                return
        initial = preferred or (self.selected_photo.path if folder is None and self.selected_photo else None)
        self.stop_gif()
        self.end_theme()
        self.end_transition()
        self.tag_origin = self.detail if self.detail.winfo_manager() == "pack" else self.home
        self.tag_hint = self.footer_hint.cget("text")
        self.tag_editor = TagEditor(self, self.library.folders.get(key, Path(key)), photos, initial,
                                    from_detail=self.tag_origin is self.detail)
        self.tag_origin.pack_forget()
        self.tag_editor.frame.pack(fill="both", expand=True)
        self.footer_hint.configure(text="Ctrl 多选  ·  Shift 连选  ·  Ctrl+S 保存 TXT")
        self.tag_editor.gallery.canvas.focus_set()

    def leave_tags(self):
        if self.tag_editor is None or not self.tag_editor.close():
            return False
        self.tag_editor = None
        if self.tag_origin is self.detail and self.folder not in self.photos_by_folder:
            self.show_home()
        else:
            self.tag_origin.pack(fill="both", expand=True)
            self.footer_hint.configure(text=self.tag_hint)
            if self.tag_origin is self.detail:
                self.root.after_idle(self.position_detail)
                self.gallery.canvas.focus_set()
            else:
                self.folder_grid.canvas.focus_set()
        return True

    def edit(self):
        paths = [path for path in self.gallery.paths() if path.suffix.lower() in IMAGE_EXTENSIONS]
        if not paths or self.loading_editor or self.tag_editor:
            return
        if self.editor:
            self.editor.add_paths(paths)
            return
        source_folder = self.folder
        self.loading_editor = True
        self.edit_button.configure(state="disabled")
        self.status.set(f"正在为编辑器打开 {len(paths)} 张图片…")

        def loaded(result, error):
            self.loading_editor = False
            self.edit_button.configure(state="normal" if self.gallery.paths() else "disabled")
            if error:
                messagebox.showerror("无法打开编辑器", str(error), parent=self.root)
                return
            layers, errors = result
            if errors:
                messagebox.showwarning("部分图片无法打开", "\n".join(errors[:8]), parent=self.root)
            if layers and self.folder == source_folder:
                self.enter_editor(layers)

        self.submit(lambda: load_layers(paths), loaded)

    def enter_editor(self, layers):
        self.stop_gif()
        self.end_theme()
        self.end_transition()
        self.detail_sashes = self.detail_pane.sashpos(0), self.left_pane.sashpos(0)
        self.browse_selection = self.gallery.paths()
        self.browse_query = self.query.get()
        self.material_folder.set(self.material_labels.get(self.folder, ""))
        self.query.set("")
        self.editor = Editor(self.detail_pane, self.p, layers, self.exported, self.submit)
        self.gallery.fit_width = True
        self.gallery.configure_area()
        self.detail_pane.forget(self.left_pane)
        self.detail_pane.insert(0, self.editor.frame, weight=5)
        self.position_editor()
        self.material_choice.pack(side="top", fill="x", before=self.thumb_content.pack_slaves()[0], pady=(0, 6))
        self.back.configure(text="‹ 返回浏览")
        self.folder_title.set("图像编辑")
        self.tag_button.pack_forget()
        self.move_button.pack_forget()
        self.edit_button.configure(text="添加为图层")
        self.maximize_button.pack(side="right", padx=(0, 7))
        self.source_button.configure(text="收起素材栏")
        self.source_button.pack(side="right", padx=(0, 7))
        self.footer_hint.configure(text="从素材栏拖入画布可添加图层")
        self.status.set("正在编辑")
        self.apply_filter()

    def editor_shortcut(self, event, action):
        if self.tag_editor and action == "export":
            self.tag_editor.save()
            return "break"
        if self.editor and event.widget.winfo_class() not in ("TEntry", "TSpinbox", "TCombobox", "Text"):
            getattr(self.editor, action)()
            return "break"

    def position_editor(self):
        # A newly inserted ttk pane has no size until Tk completes its geometry pass.
        self.detail_pane.update_idletasks()
        if self.editor and len(self.detail_pane.panes()) == 2:
            self.detail_pane.sashpos(0, max(550, self.detail_pane.winfo_width() - 310))

    def toggle_materials(self):
        """Slide the materials column in or out.

        The divider itself is left alone: resizing the panes re-fits the canvas on
        every frame, which made the picture jump sideways. The column's content is
        moved instead and clipped by its pane, so nothing visible changes size
        until the slide is over.
        """
        opening = str(self.thumbs) not in self.detail_pane.panes()
        # The pane is added before the slide, so the canvas changes width at once.
        # Freezing the auto-fit here (not at the end of the slide) is what keeps the
        # picture from being rescaled for that one frame.
        if self.editor is not None:
            self.auto_fit_before = self.editor.auto_fit
            self.editor.auto_fit = False
            if self.editor.fit_job is not None:
                self.editor.window.after_cancel(self.editor.fit_job)
                self.editor.fit_job = None
        if opening:
            self.detail_pane.add(self.thumbs, weight=2)
            self.position_editor()
        width = max(1, self.detail_pane.winfo_width() - self.detail_pane.sashpos(0))
        self.source_button.configure(text="收起素材栏" if opening else "展开素材栏")
        self.slide_materials(width, opening)

    def slide_materials(self, width, opening, duration=.34):
        if self.slide_job is not None:
            self.slide_job.cancel()
            self.slide_job = None
        content = self.thumb_content
        start = width if opening else 0
        end = 0 if opening else width

        def apply(value, _raw):
            content.place_configure(x=round(motion.tween(start, end, value)))

        def done():
            self.slide_job = None
            content.place_configure(x=0)
            # Widening the canvas used to trigger the editor's auto-fit, which rescaled
            # and recentred the picture for one frame before being undone — that frame
            # is the flash. Suppress the re-fit instead and only shift the offset, so
            # the picture is drawn in exactly the same place the whole time.
            size = auto = None
            if self.editor is not None:
                size = (self.editor.canvas.winfo_width(), self.editor.canvas.winfo_height())
                auto = getattr(self, "auto_fit_before", self.editor.auto_fit)
            if not opening:
                self.detail_pane.forget(self.thumbs)
            self.position_after_materials()
            if size is not None:
                def settle():
                    if self.editor is None:
                        return
                    # No offset fix-up is needed: the canvas keeps its left edge, and
                    # with the re-fit suppressed the picture is already where it was.
                    self.editor.auto_fit = auto
                self.root.after_idle(settle)

        if not motion.system_motion_enabled() or width < 2:
            apply(1.0)
            done()
            return
        self.slide_job = motion.Animation(self.root, duration, apply, easing=motion.ease_soft,
                                          finished=done)
        self.slide_job.start()

    def position_after_materials(self):
        if self.editor:
            self.position_editor()
        else:
            self.position_detail()

    def toggle_maximized(self, _event=None):
        self.end_theme()
        self.end_transition()
        self.restore_on_escape = self.root.state() != "zoomed"
        if self.titlebar:
            self.titlebar.maximize()
        else:
            self.root.state("zoomed" if self.restore_on_escape else "normal")
        self.sync_maximized()
        return "break"

    def sync_maximized(self):
        state = self.root.state()
        if state not in ("normal", "zoomed") or self.maximized == (state == "zoomed"):
            return
        self.maximized = state == "zoomed"
        if not self.maximized:
            self.restore_on_escape = False
        self.folder_grid.set_maximized(self.maximized)
        text = "还原窗口  F11" if self.maximized else "最大化  F11"
        self.maximize_button.configure(text=text)
        if self.tag_editor:
            self.tag_editor.maximize_button.configure(text=text)

    def escape(self, _):
        if self.tag_editor:
            if self.tag_editor.batch_panel is not None:
                self.tag_editor.close_batch()
            elif self.maximized and self.restore_on_escape:
                self.toggle_maximized()
            else:
                self.leave_tags()
            return "break"
        if self.category_settings.drag is not None:
            self.category_settings.cancel_drag()
            self.highlight_category()
            return "break"
        if self.pane_drag:
            return self.end_sash(None, commit=False)
        if self.slide_job is not None:
            self.slide_job.cancel()
            self.slide_job = None
        if self.editor and self.editor.crop_rect:
            self.editor.clear_crop()
        elif self.editor and self.editor.drag:
            self.editor.cancel_drag()
        elif self.editor and self.editor.mode == "cutout":
            self.editor.set_mode("crop")
        elif self.maximized and self.restore_on_escape:
            self.toggle_maximized()

    def back_page(self):
        if self.tag_editor:
            self.leave_tags()
        elif self.editor:
            self.leave_editor()
        elif self.folder:
            self.show_home()

    def leave_editor(self):
        if not self.editor.can_close():
            return
        self.gallery.cancel_drag()
        self.detail_pane.forget(self.editor.frame)
        self.editor.close()
        self.editor = None
        self.gallery.fit_width = False
        self.gallery.configure_area()
        if str(self.thumbs) not in self.detail_pane.panes():
            self.detail_pane.add(self.thumbs, weight=2)
        self.detail_pane.insert(0, self.left_pane, weight=3)
        self.material_choice.pack_forget()
        self.maximize_button.pack_forget()
        self.source_button.pack_forget()
        self.move_button.pack(side="right", padx=7, after=self.edit_button)
        self.tag_button.pack(side="right", after=self.move_button)
        self.edit_button.configure(text="编辑图片")
        self.back.configure(text="‹ 文件夹")
        if self.folder not in self.library.folders:
            self.show_home()
            return
        path = self.library.folders[self.folder]
        self.folder_title.set(path.name or str(path))
        self.footer_hint.configure(text="Ctrl 多选  ·  Shift 连选")
        self.query.set(self.browse_query)
        self.apply_filter(keep=False)
        selected = set(self.browse_selection)
        indices = {i for i, photo in enumerate(self.gallery.photos) if photo.path in selected}
        if indices:
            self.gallery.selected = indices
            self.gallery.current = self.gallery.anchor = min(indices)
            self.gallery.changed()
            self.gallery.see(self.gallery.current)
        self.root.after_idle(self.position_detail)
        visible = sum(bool(photos) for photos in self.photos_by_folder.values())
        unit = "张图片" if all(photo.is_image for photo in self.library.images) else "个媒体文件"
        self.status.set(f"{len(self.library.images):,} {unit}  ·  {visible:,} 个文件夹")

    def exported(self, target):
        if any(within(target, root) for root in self.settings.roots):
            self.refresh()
        else:
            self.status.set(f"已导出 {target}")

    def close(self):
        if self.moving or self.deleting or (self.editor and self.editor.exporting):
            self.status.set("请等待当前文件操作完成")
            return
        if self.editor and not self.editor.can_close():
            return
        if self.tag_editor and not self.tag_editor.close():
            return
        self.category_settings.save_width()
        self.stop_gif()
        if self.media_process and self.media_process.poll() is None:
            self.media_process.terminate()
        self.end_theme()
        self.end_transition()
        self.jobs.shutdown(wait=False, cancel_futures=True)
        self.thumbnails.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def start():
    if os.name == "nt":
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            pass
    root = tk.Tk()
    icon = Path(__file__).with_name("icon.ico")
    if icon.exists():
        with Image.open(icon) as pixels:
            root.iconphoto(True, ImageTk.PhotoImage(pixels, master=root))
    app = App(root)
    root.mainloop()
    return app


if __name__ == "__main__":
    try:
        start()
    except Exception:
        if sys.stderr is not None:
            raise
        details = traceback.format_exc()
        try:
            path = Settings().path.with_name("startup-error.log")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(details, encoding="utf-8")
            details = f"Comfy图片管理工具无法启动。详情已写入：\n{path}"
        except OSError:
            pass
        ctypes.windll.user32.MessageBoxW(0, details, "Comfy图片管理工具无法启动", 0x10)
