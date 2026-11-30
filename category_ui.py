import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from PIL import Image, ImageTk

import dialogs
import motion
from gallery import Gallery
from library import CATEGORY_SORTS, normalized
from ui import FONT, RoundedPanel, label


class CategorySettings(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, style="Settings.TFrame", padding=(7,7))
        self.app = app
        self.editing = False
        self.drag = None
        self.target = None
        self.scroll_job = None
        self.pointer = None
        self.ghost = self.marker = self.lift_job = None
        self.grabbed_row = None
        self.lift = 0
        self.width_drag = None
        self.width_dirty = False
        self.folder_ghost = self.folder_lift = self.folder_pointer = None
        self.folder_rise = 0
        self.edge = tk.Frame(app.sidebar, cursor="sb_h_double_arrow", takefocus=False)
        self.edge.bind("<Enter>", lambda _: self.paint_edge(True))
        self.edge.bind("<Leave>", lambda _: self.paint_edge())
        self.edge.bind("<ButtonPress-1>", self.start_width)
        self.edge.bind("<B1-Motion>", self.drag_width)
        self.edge.bind("<ButtonRelease-1>", self.end_width)
        self.row_font = tkfont.Font(root=parent, font=(FONT, 10, "bold"))
        self.order = tk.StringVar(self, app.settings.category_sort)
        self.name = tk.StringVar(self)
        self.order_box = ttk.Combobox(self, values=CATEGORY_SORTS, state="readonly", textvariable=self.order)
        self.order_box.pack(fill="x", pady=(5, 4))
        self.order_box.bind("<<ComboboxSelected>>", self.sort_changed)
        ttk.Label(self, text="新分类名称", style="Settings.TLabel").pack(anchor="w")
        row = ttk.Frame(self, style="Settings.TFrame")
        row.pack(fill="x", pady=3)
        ttk.Button(row, text="新增", style="Tool.TButton", command=self.create).pack(side="right", padx=(3, 0))
        self.entry = ttk.Entry(row, textvariable=self.name, width=1)
        self.entry.pack(fill="x", expand=True)
        self.entry.bind("<Return>", lambda _: self.create())
        self.remove = ttk.Button(self, text="删除所选分类", style="Delete.TButton", command=self.delete)
        self.remove.pack(fill="x", pady=(2, 3))

    def toggle(self):
        self.cancel_drag()
        self.editing = not self.editing
        a = self.app
        a.folder_grid.select_mode = self.editing
        if self.editing:
            self.pack(side="bottom", fill="x", before=a.category_canvas)
            a.gear.configure(text="完成", style="GearDone.TButton")
            self.entry.focus_set()
            self.edge.place(relx=1, rely=.02, relheight=.96, anchor="ne", width=7)
            self.edge.lift()
            self.paint_edge()
        else:
            self.pack_forget()
            a.gear.configure(text="⚙", style="Gear.TButton")
            self.edge.place_forget()
            self.end_width()
        self.name.set("")
        a.rebuild_categories()
        self.hint()

    def paint_edge(self, active=False):
        p = self.app.p
        self.edge.configure(background=p["accent"] if active or self.width_drag else p["line_hi"])

    def start_width(self, event):
        if self.editing:
            self.width_drag = event.x_root, self.app.sidebar.winfo_width()
            self.paint_edge(True)
        return "break"

    def drag_width(self, event):
        if self.editing and self.width_drag:
            x, start = self.width_drag
            width = min(364, max(210, start + event.x_root - x))
            if width != self.app.settings.category_width:
                self.app.settings.category_width = width
                self.app.sidebar.configure(width=width)
                self.width_dirty = True
        return "break"

    def end_width(self, _event=None):
        self.width_drag = None
        self.paint_edge()
        self.save_width()
        return "break"

    def save_width(self):
        if self.width_dirty:
            self.width_dirty = False
            self.app.save_settings()

    def fit_row(self, width, prefix, title, suffix):
        span = width - self.row_font.measure(prefix + suffix) - 32
        return prefix + Gallery._fit_text(title, self.row_font, span, False) + suffix

    def hint(self):
        n = len(self.app.folder_grid.paths())
        text = f"已选 {n} 个文件夹 · 拖到左侧分类" if n else "拖右边框调整栏宽 · 拖动分类调序" if self.editing else ""
        self.app.footer_hint.configure(text=text)

    def create(self):
        name = self.name.get().strip()
        if not name:
            self.entry.focus_set()
            return
        if name in self.app.settings.categories:
            self.app.status.set("该分类已存在")
            self.entry.focus_set()
            return
        self.app.settings.categories[name] = []
        self.name.set("")
        self.app.category_changed(name)
        self.app.status.set(f"已创建「{name}」，可将文件夹拖入此分类")

    def delete(self):
        kind, name = self.app.category_filter
        if kind == "category" and dialogs.askyesno("删除分类", f"删除「{name}」及其归类记录？磁盘上的文件夹会保留。",
                                                  parent=self.app.root, default="no"):
            del self.app.settings.categories[name]
            self.app.settings.category_dates.pop(name, None)
            self.app.category_changed()

    def sort_changed(self, _=None):
        self.app.settings.category_sort = self.order.get()
        self.app.category_changed()

    def destination(self, x, y):
        area = self.app.category_canvas
        local_y = y - area.winfo_rooty()
        if not (0 <= x - area.winfo_rootx() < area.winfo_width() and 0 <= local_y < area.winfo_height()):
            return None
        for (kind, name), b in self.app.category_buttons.items():
            if kind == "category" and b.winfo_rooty() <= y < b.winfo_rooty() + b.winfo_height():
                return name
        return None

    def stop_scroll(self):
        self.pointer = None
        if self.scroll_job is not None:
            self.after_cancel(self.scroll_job)
            self.scroll_job = None

    def auto_scroll(self):
        self.scroll_job = None
        if self.pointer is None:
            return
        x,y = self.pointer
        area = self.app.category_canvas
        dy = y - area.winfo_rooty()
        if not (0 <= x-area.winfo_rootx() < area.winfo_width() and 0 <= dy < area.winfo_height()):
            return
        direction = -1 if dy < 16 else 1 if dy > area.winfo_height()-16 else 0
        lo, hi = area.yview()
        if direction and ((direction < 0 and lo > 0) or (direction > 0 and hi < 1)):
            area.yview_scroll(direction, "units")
            self.scroll_job = self.after(90, self.auto_scroll)
            self.target = self.destination(x, y)
            self.app.highlight_category()
            self.place_lift()

    def track(self, x, y):
        self.pointer = x,y
        if self.scroll_job is None:
            self.scroll_job = self.after(120, self.auto_scroll)
        name = self.destination(x, y)
        if name != self.target:
            self.target = name
            self.app.highlight_category()
        return name

    def drop_folders(self, paths, x, y, released):
        if paths and not released:
            self.folder_pointer = x, y
            if self.folder_ghost is None:
                self.start_folder_lift(paths)
            self.place_folder_lift()
        else:
            self.end_folder_lift()
        if not paths:
            self.stop_scroll()
            self.target = None
            self.app.highlight_category()
            self.hint()
            return
        name = self.track(x, y)
        if not released:
            if name:
                self.app.footer_hint.configure(text=f"松开将 {len(paths)} 个文件夹归入「{name}」")
            else:
                self.hint()
            return
        self.stop_scroll()
        self.target = None
        if paths and name:
            members = self.app.settings.categories[name]
            existing = set(members)
            members.extend(path for path in map(normalized, paths) if path not in existing)
            self.app.category_changed(name)
            self.app.status.set(f"已将 {len(paths)} 个文件夹归入「{name}」")
        self.app.highlight_category()
        self.hint()

    def cancel_drag(self):
        self.stop_scroll()
        self.end_folder_lift()
        if self.grabbed_row is not None:
            self.grabbed_row.grab_release()
            self.grabbed_row = None
        if self.lift_job is not None:
            self.lift_job.cancel()
            self.lift_job = None
        for widget in (self.ghost, self.marker):
            if widget is not None:
                widget.destroy()
        self.ghost = self.marker = self.drag = self.target = None
        self.lift = 0

    def start_folder_lift(self, paths):
        app, grid = self.app, self.app.folder_grid
        index = grid.press[0] if grid.press else grid.current
        item = grid.photos[index] if index is not None else None
        ghost = self.folder_ghost = RoundedPanel(app.home, app.p, inset=7, margin=9, radius=13,
                                                  shadow=True, fill="raised", line="accent")
        title = paths[0].name if len(paths) == 1 else f"{len(paths)} 个文件夹"
        title = grid.fit_text(title, grid.name_font, 134)
        label(ghost.body, title, app.p, bg="raised", fg="text", anchor="w", bold=True).pack(
            side="bottom", fill="x", pady=(3, 0))
        cover = grid.cover_sources.get(item.cover) if item else None
        if cover:
            pixels = cover[0].copy()
            pixels.thumbnail((134, 65), Image.Resampling.BILINEAR)
            ghost.cover = ImageTk.PhotoImage(pixels, master=ghost)
            ttk.Label(ghost.body, image=ghost.cover).pack(fill="both", expand=True)

        def raise_cards(value, _):
            self.folder_rise = value
            self.place_folder_lift()

        self.folder_lift = motion.animate(self, .16, raise_cards, instant=not motion.system_motion_enabled())

    def place_folder_lift(self):
        if self.folder_ghost is None or self.folder_pointer is None:
            return
        home = self.app.home
        x, y = self.folder_pointer
        lift = self.folder_rise
        width = 150 + round(lift * 20)
        height = (111 + round(lift * 16)) if hasattr(self.folder_ghost, "cover") else 54
        x = min(home.winfo_width() - width, x - home.winfo_rootx() + 11 + round(7 * lift))
        y = min(home.winfo_height() - height, y - home.winfo_rooty() + 13 - round(21 * lift))
        self.folder_ghost.place(x=max(0, x), y=max(0, y), width=width, height=height)
        self.folder_ghost.lift()

    def end_folder_lift(self):
        if self.folder_lift is not None:
            self.folder_lift.cancel()
        if self.folder_ghost is not None:
            self.folder_ghost.destroy()
        self.folder_ghost = self.folder_lift = self.folder_pointer = None
        self.folder_rise = 0

    def start_lift(self, button):
        app = self.app
        if button.grab_current() is None:
            button.grab_set()
            self.grabbed_row = button
        self.ghost = RoundedPanel(app.home, app.p, inset=2, margin=5, radius=11,
                                  shadow=True, fill="active", line="accent")
        label(self.ghost.body, button.cget("text"), app.p, bg="active", fg="text", anchor="w",
              padx=8, bold=True).pack(fill="both", expand=True)
        self.marker = tk.Frame(app.home, background=app.p["accent"])

        def raise_row(value, _):
            self.lift = value
            self.place_lift()

        self.lift_job = motion.animate(self, .15, raise_row, instant=not motion.system_motion_enabled())

    def place_lift(self):
        if self.ghost is None or self.pointer is None:
            return
        app = self.app
        home = app.home
        source = app.category_buttons[("category", self.drag[0])]
        x, y = self.pointer
        home_x, home_y = home.winfo_rootx(), home.winfo_rooty()
        height = source.winfo_height()
        offset = max(-8, min(44, x - self.drag[1]))
        self.ghost.place(x=source.winfo_rootx() - home_x + offset + round(16 * self.lift),
                         y=y - home_y - self.drag[3] - round(5 * self.lift),
                         width=source.winfo_width() + 10, height=height + 8)
        self.ghost.lift()
        target = app.category_buttons.get(("category", self.target))
        if target is None or target is source:
            self.marker.place_forget()
            return
        edge = target.winfo_rooty()
        if y >= edge + target.winfo_height() / 2:
            edge += target.winfo_height()
        self.marker.place(x=target.winfo_rootx() - home_x + 2, y=edge - home_y - 1,
                          width=target.winfo_width() - 4, height=3)
        self.marker.lift()
        self.ghost.lift()

    def bind_row(self, button, name):
        if not self.editing:
            return
        def press(e):
            self.cancel_drag()
            button.focus_set()
            self.drag = (name, e.x_root, e.y_root, e.y)
            return "break"
        def motion(e):
            if self.drag and (self.ghost or abs(e.y_root - self.drag[2]) >= 4):
                self.track(e.x_root, e.y_root)
                if self.ghost is None:
                    self.start_lift(button)
                    self.app.highlight_category()
                self.place_lift()
            return "break"
        def release(e):
            if not self.drag:
                return "break"
            lifted = self.ghost is not None
            dest = self.destination(e.x_root, e.y_root)
            self.cancel_drag()
            if lifted and dest and dest != name:
                names = self.app.settings.category_names(self.app.folder_dates)
                names.remove(name)
                target = self.app.category_buttons[("category", dest)]
                after = e.y_root >= target.winfo_rooty() + target.winfo_height() / 2
                names.insert(names.index(dest) + int(after), name)
                self.app.settings.categories = {key: self.app.settings.categories[key] for key in names}
                self.order.set("手动排序")
                self.sort_changed()
            elif dest == name and not lifted:
                self.app.filter_category(("category", name))
            self.app.highlight_category()
            return "break"
        button.bind("<ButtonPress-1>", press)
        button.bind("<B1-Motion>", motion)
        button.bind("<ButtonRelease-1>", release)
