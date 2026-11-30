"""Theme-aware modal sheets shared by the browser and editor."""
import tkinter as tk
from tkinter import ttk, filedialog
from pathlib import Path
from typefaces import default_face, font_choices, text_font

import motion
from ui import FONT, RoundedPanel


def sheet(title, message, *, parent, confirm=False, initial=None, size=None, face="", default=None, **_):
    owner = parent.winfo_toplevel()
    p = owner._root().gallery_palette
    prior_focus, prior_grab = owner.focus_get(), owner.grab_current()
    dialog = tk.Toplevel(owner)
    dialog.withdraw()
    dialog.transient(owner)
    dialog.title(title)
    dialog.overrideredirect(True)
    panel = RoundedPanel(dialog, p, inset=18, radius=18, transparent=True)
    panel.pack(fill="both", expand=True)
    # Transparent outer pixels leave the sheet's rounded outline visible over its owner.
    key = "#010203"
    dialog.configure(background=key)
    dialog.attributes("-transparentcolor", key)
    panel.outline.bind("<Configure>", lambda _: (panel.paint(), panel.outline.configure(background=key)))
    frame = panel.body
    ttk.Label(frame, text=title, font=(FONT, 13, "bold")).pack(anchor="w", pady=(0, 8))
    ttk.Label(frame, text=message, justify="left", wraplength=388, style="Muted.TLabel").pack(anchor="w")
    writing = initial is not None
    if writing:
        entry = tk.Text(frame, height=4, width=36, wrap="word", font=(FONT, 10), padx=8, pady=6,
                        bg=p["field"], fg=p["text"], selectbackground=p["selection"],
                        selectforeground=p["selection_text"], insertbackground=p["text"],
                        relief="flat", highlightthickness=0)
        entry.pack(fill="x", pady=(9, 4))
        entry.insert("1.0", initial)
        font_size = tk.StringVar(dialog, str(size))
        line = ttk.Frame(frame)
        line.pack(fill="x")
        ttk.Label(line, text="字号（像素）").pack(side="left")
        ttk.Entry(line, textvariable=font_size, width=6).pack(side="left", padx=6)
        fonts = dict(font_choices())
        face = face or default_face()
        if face not in fonts.values():
            fonts[Path(face).name] = face
        selected = tk.StringVar(dialog,next((k for k,v in fonts.items() if v==face),next(iter(fonts))))
        fonts_row = ttk.Frame(frame)
        fonts_row.pack(fill="x",pady=(6,1))
        ttk.Label(fonts_row,text="字体").pack(side="left")
        choice = ttk.Combobox(fonts_row,state="readonly",textvariable=selected,values=list(fonts),width=21)
        choice.pack(side="left",fill="x",expand=True,padx=6)
        def pick_font():
            path = filedialog.askopenfilename(parent=dialog,title="选择字体",filetypes=[("字体","*.ttf *.otf *.ttc")])
            if path:
                try:
                    text_font(20,path)
                except (OSError,ValueError):
                    showerror("无法读取字体","请选择可用的 TTF、OTF 或 TTC 字体文件。",parent=dialog)
                    return
                name = Path(path).name
                fonts[name] = path
                choice.configure(values=list(fonts))
                selected.set(name)
        ttk.Button(fonts_row,text="字体文件…",style="Tool.TButton",command=pick_font).pack(side="right")
    result = None if writing else False

    def finish(ok):
        nonlocal result
        if ok and writing:
            try:
                n = int(font_size.get())
                if not 1 <= n <= 1000:
                    raise ValueError
            except ValueError:
                dialog.bell()
                return "break"
            result = entry.get("1.0", "end-1c"), n, fonts[selected.get()]
        elif ok:
            result = True
        dialog.destroy()
        return "break"

    actions = ttk.Frame(frame)
    actions.pack(fill="x", pady=(18, 0))
    affirmative = ttk.Button(actions, text="保存" if writing else "确认" if confirm else "好",
                             style="Accent.TButton", command=lambda: finish(True))
    affirmative.pack(side="right")
    cancel = None
    if confirm or writing:
        cancel = ttk.Button(actions, text="取消", command=lambda: finish(False))
        cancel.pack(side="right", padx=(0, 7))
    dialog.bind("<Escape>", lambda _: finish(False))
    if writing:
        dialog.bind("<Control-Return>", lambda _: finish(True))
    else:
        dialog.bind("<Return>", lambda e: finish(e.widget is affirmative or (e.widget is not cancel and default != "no")))
    dialog.protocol("WM_DELETE_WINDOW", lambda: finish(False))
    dialog.update_idletasks()
    w = max(375, dialog.winfo_reqwidth())
    h = dialog.winfo_reqheight()
    x = owner.winfo_rootx() + (owner.winfo_width() - w) // 2
    y = owner.winfo_rooty() + (owner.winfo_height() - h) // 2
    dialog.geometry(f"{w}x{h}+{x}+{y}")
    animate = motion.system_motion_enabled()
    rise = 12 if animate else 0
    # Alpha plus a short rise: the window keeps one size the whole time, so the
    # rounded panel is rendered once instead of on every animation frame.
    if animate:
        dialog.attributes("-alpha", .18)
        dialog.geometry(f"{w}x{h}+{x}+{y + rise}")
    dialog.deiconify()
    dialog.wait_visibility()
    dialog.grab_set()
    if animate:
        def grow(value, _raw):
            dialog.attributes("-alpha", .18 + .82 * value)
            dialog.geometry(f"{w}x{h}+{x}+{round(y + rise * (1 - value))}")
        motion.animate(dialog, .2, grow, easing=motion.ease_out)
    if writing:
        # A borderless sheet on Windows does not automatically receive keyboard focus.
        entry.focus_force()
    else:
        (cancel if default == "no" and cancel else affirmative).focus_set()
    try:
        dialog.wait_window()
    finally:
        if prior_grab and prior_grab.winfo_exists():
            prior_grab.grab_set()
        if prior_focus and prior_focus.winfo_exists():
            prior_focus.focus_set()
    return result


def askyesno(title, message, **kw):
    return sheet(title, message, confirm=True, **kw)


showerror = showwarning = showinfo = sheet
