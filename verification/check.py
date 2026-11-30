"""Exercise the gallery, file operations, and editor against disposable fixtures.

The suite renders its windows at 1% opacity and reads them back with PrintWindow,
so a run never puts anything on the desktop.
"""

import os
import ctypes
import io
import json
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageGrab, PngImagePlugin


BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from app import App
from editor import Mosaic, TextMark, bounds, export_image, layer_image, text_font
from library import CATEGORY_SORTS, FOLDER_SORTS, Settings, alphabetic_key, normalized
from typefaces import font_choices, text_box
from ui import CAPTION_COLOR, motion_enabled, window_bitmap, window_handle
from metadata import ComfyGraph, load_generation, read_generation, workflow_graph

WATCHDOG = 240

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
user32.GetParent.restype = ctypes.c_void_p
user32.GetParent.argtypes = [ctypes.c_void_p]
user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def assert_maximized_work_area(window):
    hwnd = ctypes.c_void_p(window_handle(window))
    user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MonitorInfo)]
    user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
    user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.POINT)]
    info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    assert user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info))
    client = wintypes.RECT()
    assert user32.GetClientRect(hwnd, ctypes.byref(client))
    origin = wintypes.POINT()
    assert user32.ClientToScreen(hwnd, ctypes.byref(origin))
    assert window.state() == "zoomed" and not window.attributes("-fullscreen")
    actual = origin.x, origin.y, origin.x + client.right, origin.y + client.bottom
    limit = info.work.left, info.work.top, info.work.right, info.work.bottom
    assert limit[0] <= actual[0] and actual[2] <= limit[2], (actual, limit)
    assert limit[1] <= actual[1] and actual[3] <= limit[3], (actual, limit)
    return info.monitor.bottom - info.work.bottom


class HiddenToplevel(tk.Toplevel):
    """Keep suite-owned windows off the desktop without changing their behaviour."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        try:
            self.attributes("-alpha", .01)
        except tk.TclError:
            pass


def watchdog():
    time.sleep(WATCHDOG)
    print("watchdog: the verification suite exceeded its budget", flush=True)
    os._exit(2)


def fixture(path, i):
    colors = ("#466f7c", "#ed9b71", "#796e9b", "#376a58", "#c5a354")
    image = Image.new("RGB", (500 + (i % 3) * 115, 400 + (i % 4) * 100), colors[i % len(colors)])
    draw = ImageDraw.Draw(image)
    w, h = image.size
    draw.ellipse((w // 2, h // 9, w // 2 + 90, h // 9 + 90), fill="#f4d99f")
    draw.polygon([(0, h), (0, h * .6), (w * .33, h * .3), (w * .68, h), (w, h)], fill="#202c42")
    draw.polygon([(w * .2, h), (w * .69, h * .58), (w, h * .72), (w, h)], fill="#4e516b")
    tags = PngImagePlugin.PngInfo()
    tags.add_text("parameters", "silhouette, sunset\nNegative prompt: blurry\nSteps: 25, Sampler: Euler a, CFG scale: 7, Seed: 12345")
    image.save(path, pnginfo=tags)


def workflow_only():
    workflow = {
        "nodes": [
            {"id": 1, "type": "CLIPTextEncode", "widgets_values": ["positive scene"]},
            {"id": 2, "type": "CLIPTextEncode", "widgets_values": ["negative phrase"]},
            {"id": 3, "type": "KSampler", "widgets_values": [42, "fixed", 25, 6, "euler", "normal", 1],
             "inputs": [{"name": "positive", "link": 1}, {"name": "negative", "link": 2}]},
        ],
        "links": [[1, 1, 0, 3, 0, "CONDITIONING"], [2, 2, 0, 3, 1, "CONDITIONING"]],
    }
    stage, = ComfyGraph(workflow_graph(workflow)).stages()
    assert (stage.positive, stage.negative, stage.params["种子"]) == ("positive scene", "negative phrase", "42")

    definition = {"id": "conditions", "inputNode": {"id": -10}, "outputNode": {"id": -20},
                  "nodes": workflow["nodes"][:2], "links": [link(i, i, 0, -20, i - 1) for i in (1, 2)]}
    workflow["definitions"] = {"subgraphs": [definition]}
    workflow["nodes"] = [{"id": 7, "type": "conditions"}, workflow["nodes"][-1]]
    workflow["links"] = [[1, 7, 0, 3, 0, "CONDITIONING"], [2, 7, 1, 3, 1, "CONDITIONING"]]
    stage, = embedded_generation("workflow", workflow).stages
    assert (stage.positive, stage.negative) == ("positive scene", "negative phrase")


def link(i, origin, port, target, slot):
    return dict(id=i, origin_id=origin, origin_slot=port, target_id=target, target_slot=slot)


def embedded_generation(tag, graph):
    stream = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_itxt(tag, json.dumps(graph))
    Image.new("RGB", (4, 4)).save(stream, format="PNG", pnginfo=metadata)
    stream.seek(0)
    with Image.open(stream) as image:
        return read_generation(image)


def alternative_workflows():
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}

    graph = {
        "1": node("CLIPTextEncodeFlux", clip_l="cloudy bay", t5xxl="evening light over a cloudy bay"),
        "2": node("FluxGuidance", conditioning=["1", 0], guidance=3.5),
        "3": node("BasicGuider", conditioning=["2", 0]),
        "4": node("RandomNoise", noise_seed=18446744073709551615),
        "5": node("KSamplerSelect", sampler_name="euler"),
        "6": node("BasicScheduler", scheduler="simple", steps=20),
        "7": node("SamplerCustomAdvanced", guider=["3", 0], noise=["4", 0], sampler=["5", 0], sigmas=["6", 0]),
        "8": node("VAEDecode", samples=["7", 0]),
        "9": node("SaveImage", images=["8", 0]),
    }
    stage, = embedded_generation("prompt", graph).stages
    assert stage.positive == "cloudy bay\nevening light over a cloudy bay"
    assert stage.negative == "" and stage.negative_unused
    assert stage.params["种子"] == "18446744073709551615"
    assert stage.params["采样器"] == "euler" and stage.params["调度器"] == "simple"
    graph["10"] = node("CLIPTextEncodeSDXL", text_g="portrait", text_l="watercolor")
    graph["11"] = node("CLIPTextEncode", text="motion blur")
    graph["3"] = node("DualCFGGuider", cond1=["1", 0], cond2=["10", 0], negative=["11", 0], cfg_conds=6)
    stage, = embedded_generation("prompt", graph).stages
    assert stage.negative == "motion blur" and not stage.negative_unused
    assert all(text in stage.positive for text in ("cloudy bay", "portrait", "watercolor"))
    assert stage.params["条件间 CFG"] == "6"


def run():
    build = BASE / ".build"
    test = build / f"gui-check-{os.getpid()}"
    gallery = test / "图库根目录"
    source, target = gallery / "创作", gallery / "归档"
    for folder in (source, target):
        folder.mkdir(parents=True)
    second_root = test / "第二根目录"
    second_root.mkdir()
    for i in range(18):
        fixture(source / f"样本-{i:02d}.png", i)
    fixture(target / "样本-00.png", 10)
    fixture(second_root / "第二图库.png", 1)
    experiments = ("工作流试验", "夜景收集", "光影练习", "山海画册", "城市街景")
    for i, name in enumerate(experiments):
        folder = gallery / name
        folder.mkdir()
        fixture(folder / "图-10.png", i)
        fixture(folder / "图-2.png", i + 3)
    os.environ["IMAGE_MANAGER_DATA"] = str(test / "settings")
    workflow_only()
    alternative_workflows()

    root = tk.Tk()
    root.geometry("1360x860+25+25")
    failures = []
    root.report_callback_exception = lambda *details: failures.append(details)
    threading.Thread(target=watchdog, daemon=True).start()
    tk.Toplevel = HiddenToplevel
    app = App(root)
    root.attributes("-alpha", .01)
    root.geometry("1360x860+25+25")

    def wait(predicate, timeout=7):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            root.update()
            if failures:
                raise failures[0][1]
            time.sleep(0.015)
        assert predicate(), "Timed out"
        root.update()
        if failures:
            raise failures[0][1]

    def screenshot(window, filename):
        window.update()
        window.lift()
        window.update()
        try:
            window_bitmap(window).save(build / filename)
        except OSError:
            print(f"Screenshot unavailable in this Windows session ({filename}).")
        assert window.winfo_width() >= 750 and window.winfo_height() > 500

    wait(lambda: not app.scanning)
    app.settings.roots = [str(gallery), str(second_root)]
    app.refresh()
    wait(lambda: not app.scanning and len(app.folder_grid.photos) == 8 and not app.folder_grid.pending)
    sample_folder = next(folder for folder in app.folder_grid.photos if folder.path.name == experiments[0])
    assert sample_folder.cover.path.name == "图-2.png"
    album = sample_folder.path
    custom = album / "图-10.png"
    with patch("app.filedialog.askopenfilename",return_value=str(custom)):
        app.choose_cover(album)
    assert next(f for f in app.folder_grid.photos if f.path == album).cover.path == custom
    assert Settings().covers[normalized(album)] == custom.name
    app.refresh()
    wait(lambda: not app.scanning)
    assert next(f for f in app.folders if f.path == album).cover.path == custom
    assert next(f for f in app.folders if f.path == album).cover.path.is_file()
    outside = second_root / "第二图库.png"
    with patch("app.messagebox.showerror") as warning:
        app.set_cover(album, outside)
        assert warning.called and Settings().covers[normalized(album)] == custom.name
    # Only move a generated fixture from this disposable album.
    paused = custom.with_suffix(".fixture")
    custom.rename(paused)
    try:
        app.refresh()
        wait(lambda: not app.scanning)
        assert next(f for f in app.folders if f.path == album).cover.path == sample_folder.cover.path
    finally:
        paused.rename(custom)
    app.refresh()
    wait(lambda: not app.scanning)
    app.set_cover(album)
    assert next(f for f in app.folders if f.path == album).cover == sample_folder.cover
    assert normalized(album) not in Settings().covers
    app.open_folder(album)
    wait(lambda: app.detail.winfo_ismapped() and app.preview_tk is not None and app.transition_job is None)
    morphs = []
    original_flight = app.fly_picture

    def record_flight(pixels, start, target, **kwargs):
        original_flight(pixels, start, target, **kwargs)
        if app.flight_cover is not None:
            morphs.append((start, target, app.flight_frame))

    app.fly_picture = record_flight
    expected_return = app.preview_flight_source()
    app.show_home()
    if motion_enabled():
        assert morphs and app.flight_cover is not None, "the return flight did not start"
        start, destination, frame = morphs[-1]
        assert start == expected_return[1] and frame[1] == start
        assert destination == app.folder_grid.cover_origin(album, app.pages)[1] and destination != start
    wait(lambda: app.transition_job is None and app.flight_cover is None)
    app.fly_picture = original_flight
    wait(lambda: not app.folder_grid.pending)
    def check_caption():
        if app.titlebar:
            assert app.titlebar.winfo_ismapped()
            assert root.winfo_rgb(app.titlebar.chrome) == root.winfo_rgb(app.p["chrome"])
            assert not app.titlebar.canvas.find_all() == ()
            # Window buttons follow the Windows layout: three hit areas on the right.
            middle = app.titlebar.canvas.winfo_height() / 2
            boxes = [app.titlebar.button_box(i) for i in range(3)]
            hits = [app.titlebar.hit((box[0] + box[2]) / 2, middle) for box in boxes]
            assert hits == [0, 1, 2], hits
            assert boxes[0][0] > app.titlebar.canvas.winfo_width() / 2, "buttons belong on the right"
            assert boxes[2][2] == app.titlebar.canvas.winfo_width(), boxes[2]
            assert app.titlebar.hit(20, middle) is None, "the left side is the title, not a button"
            style = ctypes.windll.user32.GetWindowLongW(ctypes.c_void_p(window_handle(root)), -16)
            assert not (style & 0x00C00000) and style & 0x40000
        else:
            value = ctypes.c_uint()
            assert ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(window_handle(root)), 35,
                       ctypes.byref(value), ctypes.sizeof(value)) == 0 and value.value == CAPTION_COLOR

    def check_hover():
        b = app.refresh_button
        b.state(("active",))
        root.update()
        box = window_bitmap(root)
        x, y = b.winfo_rootx() - root.winfo_rootx(), b.winfo_rooty() - root.winfo_rooty()
        expected = tuple(c // 257 for c in root.winfo_rgb(app.p["bg"]))
        for px in (x + 1, x + b.winfo_width() - 2):
            for py in (y + 1, y + b.winfo_height() - 2):
                assert max(abs(c - ref) for c, ref in zip(box.getpixel((px, py)), expected)) <= 8
        b.state(("!active",))

    def wheel(widget, delta, ctrl=False):
        widget.event_generate("<MouseWheel>",x=40,y=35,rootx=widget.winfo_rootx()+40,
                              rooty=widget.winfo_rooty()+35,delta=delta,state=4 if ctrl else 0)
        root.update()
    h0 = app.folder_grid.card
    wheel(app.folder_grid.canvas,120,True)
    assert app.folder_grid.card > h0 and app.folder_grid.card_zoom==1
    wheel(app.folder_grid.canvas,-120,True)
    assert app.folder_grid.card == h0
    check_caption()
    check_hover()
    app.gear.invoke()
    manager = app.category_settings
    assert manager.editing and not any(isinstance(w, tk.Toplevel) for w in root.winfo_children())
    for name in ("插画", "练习", "风景"):
        manager.name.set(name)
        manager.create()
    root.update()
    grid = app.folder_grid
    def point_for(index):
        grid.ensure_visible(index)
        x, y = grid.card_position(index)
        return x + 22, round(y + 22 - grid.canvas.canvasy(0))
    def pointer(widget, event, x, y, state=0):
        widget.event_generate(event, x=x, y=y, rootx=widget.winfo_rootx()+x, rooty=widget.winfo_rooty()+y, state=state)
    def click_folder(i, state):
        pos=point_for(i)
        pointer(grid.canvas, "<ButtonPress-1>", *pos, state)
        pointer(grid.canvas, "<ButtonRelease-1>", *pos, state)
    def drag_to(widget, start, dest, dy=8):
        root.update()
        x,y=start
        rx,ry=dest.winfo_rootx()+17,dest.winfo_rooty()+dy
        pointer(widget,"<ButtonPress-1>",x,y)
        pointer(widget,"<B1-Motion>",rx-widget.winfo_rootx(),ry-widget.winfo_rooty(),256)
        pointer(widget,"<ButtonRelease-1>",rx-widget.winfo_rootx(),ry-widget.winfo_rooty())
    click_folder(0,0)
    click_folder(2,4)
    assert grid.selected == {0,2} and app.folder is None
    click_folder(4,1)
    assert grid.selected == {2,3,4} and app.folder is None
    expected = {normalized(grid.photos[i].path) for i in grid.selected}
    drag_to(grid.canvas, point_for(2), app.category_buttons[("category","风景")])
    assert set(Settings().categories["风景"]) == expected
    idx = next(i for i, f in enumerate(grid.photos) if f.path == source)
    grid.set_selection(idx)
    drag_to(grid.canvas, point_for(idx), app.category_buttons[("category","插画")])
    assert app.settings.categories["插画"] == [normalized(source)], (grid.selected, app.settings.categories, idx, grid.press)
    root.update()
    drag_to(app.category_buttons[("category","风景")], (15,12), app.category_buttons[("category","练习")],3)
    assert list(Settings().categories) == ["插画", "风景", "练习"]
    for order in CATEGORY_SORTS[1:]:
        manager.order.set(order)
        manager.sort_changed()
        assert [name for kind,name in app.category_buttons if kind=="category"] == app.settings.category_names(app.folder_dates)
    app.filter_category(("category","练习"))
    with patch("category_ui.dialogs.askyesno", return_value=True):
        manager.delete()
    assert "练习" not in Settings().categories and source.is_dir()
    assert sorted(("广州", "北京", "上海"), key=alphabetic_key) == ["北京", "广州", "上海"]
    manager.order.set(CATEGORY_SORTS[0])
    manager.sort_changed()
    app.filter_category(("all",""))
    app.filter_category(("category","风景"))
    screenshot(root, "v5-categories.png")
    app.filter_category(("all",""))
    app.gear.invoke()
    assert not manager.editing
    for i, order in enumerate(FOLDER_SORTS):
        app.folder_sort.set(order)
        app.sort_folders()
        values = [alphabetic_key(f.path.name) if i < 2 else f.modified for f in app.folder_grid.photos]
        offset = 0
        for _, size in app.folder_grid.groups:
            group = values[offset:offset + size]
            assert group == sorted(group, reverse=i in (1, 2))
            offset += size
        assert offset == len(values)
    app.folder_sort.set(FOLDER_SORTS[0])
    app.sort_folders()
    screenshot(root, "v5-home-dark.png")
    app.toggle_theme()
    assert app.settings.theme == "light"
    if motion_enabled():
        assert app.theme_cover is not None, "the theme reveal did not start"
        layer = app.theme_cover
        x, y, _, _ = app.window_bounds()
        center = (app.theme_button.winfo_rootx() + app.theme_button.winfo_width() // 2 - x,
                  app.theme_button.winfo_rooty() + app.theme_button.winfo_height() // 2 - y)
        user32.GetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.PtInRegion.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        region = gdi32.CreateRectRgn(0, 0, 1, 1)
        try:
            wait(lambda: app.theme_job.raw >= .3)
            assert user32.GetWindowRgn(layer.handle, region)
            assert not gdi32.PtInRegion(region, *center)
            assert gdi32.PtInRegion(region, 0, layer.height - 1)
        finally:
            gdi32.DeleteObject(region)
    wait(lambda: app.theme_job is None and app.theme_cover is None)
    check_caption()
    check_hover()
    wait(lambda: app.folder_grid.draw_job is None and not app.folder_grid.pending)
    screenshot(root, "v5-home-light.png")
    app.toggle_theme()
    wait(lambda: app.theme_job is None and app.theme_cover is None)
    app.filter_category(("category", "插画"))
    assert [item.path for item in app.folder_grid.photos] == [source]
    app.set_cover(source, source/"样本-01.png")
    wait(lambda: any(photo.path == source/"样本-01.png" for photo in app.folder_grid.cover_sources))
    canvas = app.folder_grid.canvas
    expected_open = app.folder_grid.cover_origin(source, app.pages)
    app.fly_picture = record_flight
    canvas.event_generate("<Button-1>", x=40, y=40)
    canvas.event_generate("<ButtonRelease-1>", x=40, y=40)
    wait(lambda: app.folder == normalized(source) and app.detail.winfo_ismapped())
    assert not app.refresh_button.winfo_ismapped() and root.title() == "Comfy图片管理工具"
    if motion_enabled():
        start, destination, frame = morphs[-1]
        assert start == expected_open[1] and frame[1] == start
        assert destination == app._preview_rect(app.folder_grid.cover_sources[expected_open[0]][1])
        assert start != destination
    wait(lambda: app.transition_job is None and app.flight_cover is None)
    app.fly_picture = original_flight
    assert len(app.gallery.photos) == 18
    assert app.selected_photo.path.name == "样本-00.png"
    wait(lambda: app.metadata is not None and not app.gallery.pending)
    assert app.metadata.source == "WebUI"
    assert app.metadata.stages[0].params["种子"] == "12345"
    assert app.prompt_text[1].get("1.0", "end-1c") == "blurry"
    assert app.preview.winfo_rootx() < app.gallery.canvas.winfo_rootx()
    gallery_view = app.gallery
    gallery_width = gallery_view.width
    gallery_height = gallery_view.card
    normal = root.winfo_width()
    if root.winfo_screenwidth() > normal + 80:
        for expand, restore in ((app.titlebar.maximize, app.titlebar.maximize),
                                (app.toggle_maximized, app.toggle_maximized)):
            expand()
            wait(lambda: root.winfo_width() > normal and gallery_view.resize_job is None
                 and gallery_view.width > gallery_width)
            assert_maximized_work_area(root)
            assert gallery_view.card > gallery_height
            span = gallery_view.canvas.winfo_width()
            row = gallery_view.width * gallery_view.columns + gallery_view.gap * (gallery_view.columns - 1)
            assert span - row <= 2 * gallery_view.inset + gallery_view.columns
            assert gallery_view.thumbnail_key(gallery_view.photos[0])[1] == gallery_view.width - 6
            restore()
            wait(lambda: root.winfo_width() == normal and gallery_view.resize_job is None
                 and gallery_view.width == gallery_width)

    # Sample the four blue edges of the first tile with other tiles to its right and below.
    assert gallery_view.columns >= 2 and len(gallery_view.photos) > gallery_view.columns
    wait(lambda: bool(gallery_view.canvas.find_withtag("selection-ring")))
    grid = gallery_view.canvas
    left = grid.winfo_rootx() - root.winfo_rootx() + gallery_view.padding
    top = round(grid.winfo_rooty() - root.winfo_rooty() + gallery_view.padding - grid.canvasy(0))
    width, height = gallery_view.width, gallery_view.card
    pixels = window_bitmap(root)
    accent = tuple(channel // 257 for channel in root.winfo_rgb(app.p["accent"]))
    for point in ((left + width // 2, top + 2), (left + width - 2, top + height // 2),
                  (left + width // 2, top + height - 2), (left + 2, top + height // 2)):
        assert pixels.getpixel(point) == accent, (point, pixels.getpixel(point), accent)

    for pane, vertical in ((app.detail_pane,False),(app.left_pane,True)):
        original = pane.sashpos(0)
        start = (35,original+2) if vertical else (original+2,35)
        pointer(pane,"<ButtonPress-1>",*start)
        assert app.dragging_sash
        for d in range(4, 100, 7):
            pointer(pane,"<B1-Motion>", start[0]+(0 if vertical else d), start[1]+(d if vertical else 0), 256)
            root.update()
        pointer(pane,"<ButtonRelease-1>", start[0]+(0 if vertical else d), start[1]+(d if vertical else 0))
        assert not app.dragging_sash and pane.sashpos(0) != original
        pane.sashpos(0,original)
    wait(lambda: app.preview_tk and app.preview_rendering is None)
    wheel(app.preview,120)
    assert app.viewer.scale is not None and "%" in app.preview_scale_label.get()
    previous_scale = app.viewer.scale
    wheel(app.preview,120,True)
    assert app.viewer.scale == previous_scale and app.gallery.card_zoom==1
    wheel(app.gallery.canvas,-120,True)
    assert app.gallery.card_zoom==0 and app.folder_grid.card_zoom==0
    wheel(app.preview,-120)
    assert app.viewer.scale < previous_scale
    for _ in range(7):
        wheel(app.preview,120)
    wait(lambda: app.preview_rendered and app.preview_rendered[1:4] == app.viewer.tile(
        app.preview_image,app.preview.winfo_width(),app.preview.winfo_height()))
    retained = app.preview_bitmap
    initial_tile = app.preview_rendered
    app.preview.event_generate("<ButtonPress-1>",x=45,y=44)
    for i in range(12):
        app.preview.event_generate("<B1-Motion>",x=45+i*6,y=44+i*3,state=256)
        root.update()
        assert app.preview.find_withtag(retained), "the preview bitmap item disappeared"
        assert app.preview.itemcget(retained, "image"), (
            f"preview lost its frame (poster={app.preview_poster is not None}, "
            f"rendering={app.preview_rendering is not None}, tk={app.preview_tk is not None}, "
            f"source_is_image={app.preview_source is app.preview_image})")
    wait(lambda: app.preview_rendered[1:4] == app.viewer.tile(app.preview_image,app.preview.winfo_width(),app.preview.winfo_height()))
    assert app.preview_rendered != initial_tile
    app.fit_view.invoke()
    assert app.viewer.scale is None
    original = app.open_preview(app.selected_photo.path)
    bar = next(w for w in original.winfo_children() if w.winfo_class() == "TFrame")
    view_canvas = next(w for w in original.winfo_children() if w.winfo_class() == "Canvas")
    original.update()
    assert original.titlebar.winfo_ismapped() and original.titlebar.chrome == app.p["preview"]
    assert original.titlebar.canvas.find_all()
    hwnd = ctypes.c_void_p(window_handle(original))
    assert not ctypes.windll.user32.GetWindowLongW(hwnd,-16) & 0x00C00000
    from ctypes import wintypes
    full = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(full))
    client = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(client))
    # The client must own the caption strip: only the resize border may remain.
    assert client.bottom >= (full.bottom - full.top) - 16, (client.bottom, full.bottom - full.top)
    assert client.right >= (full.right - full.left) - 16, (client.right, full.right - full.left)
    original_size = original.winfo_width(), original.winfo_height()
    original.titlebar.maximize()
    wait(lambda: original.state() == "zoomed" and (original.winfo_width(), original.winfo_height()) != original_size)
    assert_maximized_work_area(original)
    original.titlebar.maximize()
    wait(lambda: original.state() == "normal" and (original.winfo_width(), original.winfo_height()) == original_size)
    percentage = next(w for w in bar.winfo_children() if w.winfo_class()=="TLabel")
    def zoom_value():
        return str(root.getvar(percentage.cget("textvariable")))
    wait(lambda: zoom_value().endswith("%"))
    a = zoom_value()
    wheel(view_canvas,120)
    wait(lambda: zoom_value()!=a)
    wheel(view_canvas,-120)
    wait(lambda: zoom_value()==a)
    original.focus_force()
    root.update()
    first = app.selected_photo.path.name
    original.event_generate("<KeyPress-Right>")
    wait(lambda: original.title() == app.gallery.photos[1].path.name and zoom_value().endswith("%"))
    original.event_generate("<KeyPress-Left>")
    wait(lambda: original.title() == first and zoom_value().endswith("%"))
    original.destroy()
    app.resize_prompts(2)
    assert app.prompt_size == 12
    screenshot(root, "v5-detail-dark.png")
    app.toggle_theme()
    wait(lambda: app.theme_job is None and app.theme_cover is None)
    screenshot(root, "v5-detail-light.png")
    app.toggle_theme()
    wait(lambda: app.theme_job is None and app.theme_cover is None)

    app.gallery.set_selection(0)
    app.gallery.set_selection(1, 4)
    def unexpected_dialog(title, message, **_):
        raise AssertionError(f"{title}: {message}")

    with (patch("app.filedialog.askdirectory", return_value=str(target)),
          patch("app.messagebox.showinfo"),
          patch("app.messagebox.showwarning", side_effect=unexpected_dialog),
          patch("app.messagebox.showerror", side_effect=unexpected_dialog)):
        app.move()
        wait(lambda: not app.moving and not app.scanning)
    assert (target / "样本-00 (1).png").exists() and (target / "样本-01.png").exists()
    assert not (source / "样本-00.png").exists() and len(app.gallery.photos) == 16
    assert app.settings.path.exists()

    app.show_home()
    assert [item.path for item in app.folder_grid.photos] == [source]
    app.filter_category(("all", ""))
    app.open_folder(target)
    app.edit()
    wait(lambda: bool(app.editor))
    editor = app.editor
    assert editor.frame.winfo_toplevel() == root
    assert not app.refresh_button.winfo_ismapped()
    assert editor.listing.item("0", "image") and not editor.controls.winfo_manager()
    root.update()
    geometry = editor.canvas.winfo_geometry()
    editor.layer_toggle.invoke()
    root.update()
    assert editor.canvas.winfo_geometry() == geometry
    assert editor.controls.winfo_width() >= 280 and editor.controls.winfo_height() < editor.canvas.winfo_height()*0.8
    assert editor.controls.winfo_manager()
    wait(lambda: editor.controls.job is None)
    top = int(editor.controls.place_info()["y"])
    editor.settings_toggle.invoke()
    root.update()
    assert editor.controls.winfo_ismapped() and editor.options.winfo_ismapped()
    if motion_enabled():
        assert int(editor.controls.place_info()["y"]) < editor.controls.target_y
    wait(lambda: editor.controls.job is None)
    assert editor.controls.winfo_y() >= editor.options.winfo_y()+editor.options.winfo_height()
    assert editor.canvas.winfo_geometry() == geometry
    editor.settings_toggle.invoke()
    wait(lambda: editor.controls.job is None)
    assert int(editor.controls.place_info()["y"]) == top
    editor.layer_toggle.invoke()
    editor.settings_toggle.invoke()
    root.update()
    assert editor.canvas.winfo_geometry() == geometry and editor.options.winfo_ismapped()
    editor.layer_toggle.invoke()
    wait(lambda: editor.controls.job is None)
    assert editor.options.winfo_ismapped() and editor.controls.winfo_y() >= editor.options.winfo_height()+8
    editor.layer_toggle.invoke()
    assert editor.options.winfo_ismapped()
    screenshot(root,"v5-editor-settings.png")
    editor.zoom_percent.set("75")
    editor.apply_zoom()
    assert editor.zoom == .75
    editor.zoom_step.set(25)
    editor.wheel(type("Wheel",(),{"x":30,"y":40,"delta":120})())
    assert abs(editor.zoom - .9375)<.0001
    editor.settings_toggle.invoke()
    editor.fit()
    app.maximize_button.invoke()
    wait(lambda: root.state() == "zoomed" and app.maximized)
    assert_maximized_work_area(root)
    app.escape(None)
    wait(lambda: root.state() == "normal" and not app.maximized)
    if app.titlebar:
        app.titlebar.maximize()
        wait(lambda: root.state() == "zoomed")
        app.titlebar.maximize()
        wait(lambda: root.state() == "normal")
    slides = []
    original_slide = app.slide_materials

    def record_slide(width, opening, duration=.24):
        slides.append((width, opening))
        return original_slide(width, opening, duration)

    app.slide_materials = record_slide
    canvas_width = app.editor.canvas.winfo_width()
    app.toggle_materials()
    assert app.slide_job is not None or not motion_enabled()
    wait(lambda: str(app.thumbs) not in app.detail_pane.panes())
    wait(lambda: app.slide_job is None)
    app.toggle_materials()
    wait(lambda: str(app.thumbs) in app.detail_pane.panes())
    wait(lambda: app.slide_job is None)
    # The canvas must not be resized while the column slides, or the picture jumps.
    assert [entry[1] for entry in slides] == [False, True], slides
    assert slides[0][0] > 0 and slides[1][0] > 0, slides
    app.material_folder.set(app.material_labels[normalized(source)])
    app.material_choice.event_generate("<<ComboboxSelected>>")
    assert all(photo.path.parent == source for photo in app.gallery.photos)
    app.material_folder.set(app.material_labels[normalized(target)])
    app.material_choice.event_generate("<<ComboboxSelected>>")
    wait(lambda: app.gallery.canvas.winfo_ismapped())
    wait(lambda: editor.canvas.winfo_width() > 40 and editor.render_job is None and editor.fit_job is None)
    assert len(editor.layers) == 1
    x0, y0, x1, y1 = bounds(editor.layers)
    nx, ny = editor.surface((x0 + x1) / 2, (y0 + y1) / 2)
    assert abs(nx - editor.canvas.winfo_width() / 2) < 1
    assert abs(ny - editor.canvas.winfo_height() / 2) < 1
    canvas = app.gallery.canvas
    row, col = divmod(1, app.gallery.columns)
    source_x = app.gallery.padding + col * (app.gallery.width + app.gallery.gap) + 22
    source_y = app.gallery.padding + row * (app.gallery.card + app.gallery.gap) + 22
    screenshot(root, "v5-editor-layout.png")
    drop_x, drop_y = editor.canvas.winfo_rootx() + 150, editor.canvas.winfo_rooty() + 160
    drag_x, drag_y = drop_x - canvas.winfo_rootx(), drop_y - canvas.winfo_rooty()
    canvas.event_generate("<Button-1>", x=source_x, y=source_y,
                          rootx=source_x + canvas.winfo_rootx(), rooty=source_y + canvas.winfo_rooty())
    canvas.event_generate("<Motion>", state=256, x=drag_x, y=drag_y, rootx=drop_x, rooty=drop_y)
    assert editor.drop_count == 1, (editor.canvas.winfo_geometry(), canvas.winfo_geometry(), app.gallery.press,
                                    app.gallery.dragged, canvas.winfo_ismapped(), source_x, source_y, drag_x, drag_y)
    canvas.event_generate("<ButtonRelease-1>", x=drag_x, y=drag_y, rootx=drop_x, rooty=drop_y)
    wait(lambda: len(editor.layers) == 2)
    assert editor.drop_count == 0 and editor.layers[-1].path == app.gallery.photos[1].path
    assert all(editor.listing.item(i, "image") for i in editor.listing.get_children())
    editor.listing.selection_set("0")
    wait(lambda: editor.active == 0)
    with patch("editor.messagebox.askyesno", return_value=False):
        app.leave_editor()
        assert app.editor == editor
    editor.columns.set(2)
    editor.arrange()
    x, y = editor.surface(15, 15)

    def event(x, y):
        return type("Pointer", (), {"x": round(x), "y": round(y)})()

    editor.set_mode("paint")
    editor.pressed(event(x, y))
    editor.motion(event(x + 50, y + 21))
    editor.released(event(x + 50, y + 21))
    assert len(editor.layers[0].strokes) == 1
    editor.undo()
    assert not editor.layers[0].strokes
    editor.redo()
    assert editor.layers[0].strokes
    # Dragging a grip resizes the picture and keeps its proportions.
    editor.set_mode("move")
    original = editor.layers[0]
    grip = editor.surface(*editor.handles(original.box)["se"])
    assert editor.resize_target(editor.world(*grip)) == "se", "the corner grip must be grab-able"
    editor.pressed(event(*grip))
    editor.motion(event(grip[0] + 44, grip[1] + 34))
    editor.released(event(grip[0] + 44, grip[1] + 34))
    grown = editor.layers[0]
    assert grown.width > original.width, "dragging the corner must enlarge the picture"
    assert grown.scale > 1, "the layer must carry the new scale"
    assert abs(grown.width / grown.height - original.width / original.height) < .03, \
        "resizing must keep the aspect ratio"
    editor.undo()
    assert editor.layers[0].width == original.width, "undo must restore the original size"
    editor.set_mode("paint")
    editor.set_mode("crop")
    editor.pressed(event(x, y))
    editor.motion(event(x + 110, y + 110))
    editor.released(event(x + 110, y + 110))
    assert editor.crop_rect is not None, "a crop drag must leave a pending rectangle"
    assert editor.layers[0].width == editor.layers[0].source.width, "cropping must wait for confirm"
    editor.apply_crop()
    assert editor.crop_rect is None and editor.layers[0].width < editor.layers[0].source.width
    # Apply each shaped crop, inspect exported alpha and undo it.
    for shape in ("圆形","椭圆","正方形","圆角矩形"):
        editor.crop_shape.set(shape)
        l = editor.layers[0]
        a = editor.surface(l.x+3,l.y+3)
        b = editor.surface(l.x+l.width-2,l.y+l.height*.63)
        editor.pressed(event(*a))
        editor.motion(event(*b))
        editor.released(event(*b))
        editor.apply_crop()
        shaped = editor.layers[0]
        raster = layer_image(shaped)
        if shape != "正方形":
            assert raster.getpixel((0,0))[3] == 0 and raster.getpixel((raster.width//2,raster.height//2))[3] == 255
        if shape in ("圆形","正方形"):
            assert shaped.width == shaped.height
        sample = test / (shape+".png")
        export_image((shaped,), sample, (0,0,0,0), True)
        with Image.open(sample) as exported:
            assert exported.size == raster.size and exported.getchannel("A").tobytes() == raster.getchannel("A").tobytes()
        editor.undo()
    editor.select_layer(1, True)
    l = editor.layers[1]
    anchor = editor.surface(l.x+l.width*.5,l.y+l.height*.4)
    other = editor.surface(l.x+l.width*.75,l.y+l.height*.7)
    editor.set_mode("mosaic")
    editor.brush.set(90)
    editor.block_size.set(30)
    editor.pressed(event(*anchor))
    editor.motion(event(*other))
    editor.render()
    editor.released(event(*other))
    changed = editor.layers[1]
    assert isinstance(changed.strokes[-1], Mosaic) and changed.strokes[-1].width == 90
    assert ImageChops.difference(layer_image(changed).convert("RGB"),layer_image(l).convert("RGB")).getbbox()
    editor.set_mode("text")
    chosen = font_choices()["宋体"]
    with patch("editor.messagebox.sheet", return_value=("标题 A",33,chosen)):
        editor.pressed(event(*anchor))
    mark=editor.layers[1].strokes[-1]
    assert isinstance(mark, TextMark) and mark.size==33
    assert mark.face == chosen
    def mark_coords(x,y):
        return editor.surface(l.x+x-l.crop[0],l.y+y-l.crop[1])
    assert editor.text_face == font_choices()["宋体"]
    box=text_box(mark)
    for handle, (mx,my) in editor.handles(box).items():
        editor.hover_text(event(*mark_coords(mx,my)))
        expected = {"n":"size_ns","s":"size_ns","e":"size_we","w":"size_we",
                    "nw":"size_nw_se","se":"size_nw_se","ne":"size_ne_sw","sw":"size_ne_sw"}[handle]
        assert str(editor.canvas.cget("cursor")) == expected
    editor.hover_text(event(*mark_coords((box[0]+box[2])/2,(box[1]+box[3])/2)))
    assert str(editor.canvas.cget("cursor")) == "xterm"
    assert editor.hover_box is not None and editor.hint and "单击" in editor.hint
    editor.hover_text(event(-100,-100))
    assert str(editor.canvas.cget("cursor")) == ""
    assert editor.hover_box is None
    mid=((box[0]+box[2])/2,(box[1]+box[3])/2)
    hit=mark_coords(*mid)
    with patch("editor.messagebox.sheet", return_value=("新文字",26,chosen)):
        editor.double_click(event(*hit))
    assert len(editor.layers[1].strokes)==2 and editor.layers[1].strokes[-1].text=="新文字"
    assert ImageChops.difference(layer_image(editor.layers[1]).convert("RGB"),layer_image(changed).convert("RGB")).getbbox()
    # A press on the text body that does not move is a click, and a click edits.
    m = editor.layers[1].strokes[-1]
    x0,y0,x1,y1 = text_box(m)
    x,y=mark_coords((x0+x1)/2,(y0+y1)/2)
    with patch("editor.messagebox.sheet", return_value=("点开的文字",30,chosen)) as sheet_call:
        editor.pressed(event(x,y))
        editor.released(event(x,y))
        assert sheet_call.called
    assert editor.layers[1].strokes[-1].text == "点开的文字"
    editor.undo()
    assert editor.layers[1].strokes[-1].text == "新文字"
    m = editor.layers[1].strokes[-1]
    x0,y0,x1,y1 = text_box(m)
    x,y=mark_coords((x0+x1)/2,(y0+y1)/2)
    editor.pressed(event(x,y))
    editor.motion(event(x+40,y-15))
    editor.released(event(x+40,y-15))
    moved=editor.layers[1].strokes[-1]
    assert moved.point!=m.point and moved.box==m.box
    x,y=mark_coords(*text_box(moved)[2:])
    editor.pressed(event(x,y))
    editor.released(event(x+65,y+32))
    sized=editor.layers[1].strokes[-1]
    assert sized.box and sized.box[0]>x1-x0 and sized.point==moved.point
    editor.undo()
    assert editor.layers[1].strokes[-1] == moved
    editor.redo()
    editor.text_size.set(39)
    editor.apply_text_size()
    assert editor.layers[1].strokes[-1].size==39
    assert len([k for k in font_choices() if k.endswith("（内置）")])==3
    assert all(Path(v).exists() for k,v in font_choices().items() if k.endswith("（内置）"))
    assert editor.cached_composite(changed) is not None
    assert layer_image(changed).tobytes() == layer_image(changed,composite=editor.cached_composite(changed)).tobytes()
    editor.layer_toggle.invoke()
    editor.arrange()
    wait(lambda: editor.render_job is None)
    screenshot(editor.window, "v5-editor-dark.png")
    result = test / "拼接.png"
    with patch("editor.filedialog.asksaveasfilename", return_value=str(result)):
        editor.export()
        wait(lambda: not editor.exporting)
    assert result.exists()
    with Image.open(result) as joined:
        assert joined.width > editor.layers[-1].width
    single = test / "裁剪.png"
    export_image(editor.layers[:1], single, "white", True)
    assert load_generation(single).stages[0].params["种子"] == "12345"
    app.leave_editor()
    wait(lambda: app.editor is None and app.left_pane.winfo_ismapped())
    assert app.folder == normalized(target)
    app.back_page()
    wait(lambda: app.home.winfo_ismapped() and app.refresh_button.winfo_ismapped())

    doomed = second_root / "临时删除测试"
    child = doomed / "子目录"
    child.mkdir(parents=True)
    (child / "说明.txt").write_text("fixture", encoding="utf-8")
    fixture(doomed / "样本.png", 1)
    app.refresh()
    wait(lambda: not app.scanning and normalized(child) in app.library.folders)
    app.settings.categories["插画"].append(normalized(child))
    app.category_changed("插画")
    for answers in ([False], [True, False]):
        with patch("app.messagebox.askyesno", side_effect=answers) as confirm, patch("app.recycle_folder") as recycle:
            app.delete_folder(doomed)
            assert confirm.call_count == len(answers) and not recycle.called and child.exists()
    with (patch("app.messagebox.askyesno", side_effect=[True, True]) as confirm,
          patch("app.messagebox.showerror", side_effect=unexpected_dialog)):
        app.delete_folder(doomed)
        wait(lambda: not app.deleting and not app.scanning, 20)
        assert confirm.call_count == 2 and not doomed.exists() and normalized(child) not in app.library.folders
        assert normalized(child) not in Settings().categories["插画"]
    assert (second_root / "第二图库.png").exists()
    import dialogs
    def dismiss_sheet():
        dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel) and w.winfo_exists())
        assert dialog.overrideredirect() and dialog.title() == "离开编辑"
        dialog.event_generate("<Escape>")
    root.after(200,dismiss_sheet)
    assert not dialogs.askyesno("离开编辑", "放弃尚未导出的修改？", parent=root, default="no")
    def fill_text_sheet(custom=True):
        dialog = next(w for w in root.winfo_children() if isinstance(w,tk.Toplevel) and w.winfo_exists())
        children = list(dialog.winfo_children())
        for w in children:
            children.extend(w.winfo_children())
        entry = next(w for w in children if w.winfo_class()=="Text")
        entry.insert("end","Typography")
        size = next(w for w in children if w.winfo_class()=="TEntry")
        size.delete(0,"end")
        size.insert(0,"47")
        choice = next(w for w in children if w.winfo_class()=="TCombobox")
        assert choice.get()=="宋体" and dialog.focus_get() == entry
        if custom:
            choice.set("DejaVuSerif（内置）")
        confirm = next(w for w in children if w.winfo_class()=="TButton" and w.cget("text")=="保存")
        confirm.invoke()
    root.after(180,lambda:fill_text_sheet(False))
    assert dialogs.sheet("添加文字","输入文字",parent=root,initial="",size=40) == ("Typography",47,font_choices()["宋体"])
    root.after(180,fill_text_sheet)
    typed = dialogs.sheet("添加文字","输入文字",parent=root,initial="",size=40)
    assert typed == ("Typography",47,font_choices()["DejaVuSerif（内置）"])
    app.close()
    print("Passed: metadata, folder covers, categories and sorting, hover corners, window chrome, "
          "page transition, full screen, drag, layers, text cursors and click-to-edit, export, "
          "and two-step folder deletion.")


if __name__ == "__main__":
    run()
