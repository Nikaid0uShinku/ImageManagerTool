"""Verify grouped folders, caption editing and training crops with local fixtures."""

import os
import sys
import tempfile
import time
import wave
from contextlib import nullcontext
from unittest.mock import patch

from check import BASE, HiddenToplevel, assert_maximized_work_area, fixture, tk, window_bitmap
from app import App
from editor import Editor, crop_in_source, crop_on_canvas, export_image, layer_image, load_layer
from library import Settings, normalized
from person_crop import person_mask
from tag_editor import read_captions, split_tags, write_captions

from pathlib import Path
from tkinter import ttk
from PIL import Image, ImageDraw


def wait(root, predicate):
    deadline = time.monotonic() + 7
    while time.monotonic() < deadline:
        root.update()
        if getattr(root, "test_failures", ()):
            raise root.test_failures[0][1]
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError("Timed out")


def widgets(parent, kind):
    for child in parent.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from widgets(child, kind)


def button(parent, text):
    return next(widget for widget in widgets(parent, ttk.Button) if widget.cget("text") == text)


def pointer(widget, event, x, y, state=0):
    widget.event_generate(event, x=x, y=y, rootx=widget.winfo_rootx() + x,
                          rooty=widget.winfo_rooty() + y, state=state)


def capture(window, name):
    window.update()
    try:
        window_bitmap(window).save(BASE / ".build" / name)
    except OSError:
        pass


def run(path, sample=None):
    root_dir = path / "图库"
    source, secondary, uncategorized = (root_dir / name for name in ("素材", "示例", "其它"))
    empty = root_dir / "空素材"
    for folder in (source, secondary, uncategorized, empty):
        folder.mkdir(parents=True)
    a, b, c, d = (source / f"训练-{i}.png" for i in range(4))
    assert person_mask(Image.new("RGBA", (128, 128), "#4e78a6")) is None
    if sample:
        with Image.open(sample) as original:
            photo = original.resize((120, 90)).convert("RGBA")
        expected_mask = person_mask(photo)
        assert expected_mask is not None and expected_mask.getextrema() == (0, 255)
        detector = nullcontext()
    else:
        photo = Image.new("RGBA", (120, 90), "white")
        photo.paste("#4e78a6", (8, 5, 110, 82))
        expected_mask = Image.new("L", photo.size)
        ImageDraw.Draw(expected_mask).polygon(((10, 30), (59, 5), (111, 31), (67, 80), (44, 69)), fill=255)
        detector = patch("editor.person_mask", return_value=expected_mask)
    photo.save(a)
    for i, image in enumerate((b, c, d, secondary / "示例.png", uncategorized / "其它.png")):
        fixture(image, i)
    animated = uncategorized / "动态.gif"
    frames = [Image.new("RGB", (80, 45), color) for color in ("#c26349", "#456fbb", "#2c9562")]
    frames[0].save(animated, save_all=True, append_images=frames[1:], duration=75, loop=0)
    audio = uncategorized / "音频.wav"
    with wave.open(str(audio), "wb") as sound:
        sound.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        sound.writeframes(b"\x00" * 16000)
    a.with_suffix(".txt").write_text("blue, CAT，blue\n角色", encoding="utf-8-sig")
    b.with_suffix(".txt").write_text("blue sky, dog", encoding="utf-8")
    d.with_suffix(".txt").write_bytes(b"\xff\xfe\xff")
    os.environ["IMAGE_MANAGER_DATA"] = str(path / "settings")
    settings = Settings()
    settings.roots = [str(root_dir)]
    settings.categories = {"长名称示例分类 — 用于检查可调宽度": [normalized(source)],
                           "示例分类": [normalized(source), normalized(secondary), normalized(empty)]}
    settings.save()
    root = tk.Tk()
    root.attributes("-alpha", .01)
    tk.Toplevel = HiddenToplevel
    failures = []
    root.test_failures = failures
    root.report_callback_exception = lambda *details: failures.append(details)
    app = App(root)
    wait(root, lambda: not app.scanning and len(app.folder_grid.photos) == 4)
    grid = app.folder_grid
    title = next(iter(settings.categories))
    assert grid.groups == ((title, 1), ("示例分类", 2), ("未分类", 1))
    assert normalized(empty) in app.library.folders and not any(folder.path == empty for folder in grid.photos)
    assert [item.path for item in grid.photos].count(source) == 2
    assert grid.hit(grid.padding + 5, grid.group_tops[0] + 10) is None
    for index in range(len(grid.photos)):
        grid.ensure_visible(index)
        x, y = grid.card_position(index)
        assert grid.hit(x + 5, y + 5 - grid.canvas.canvasy(0)) == index
    root.focus_force()
    root.update()
    root.event_generate("<F11>")
    wait(root, lambda: app.maximized and grid.columns == 6)
    assert grid.columns == 6 and grid.padding <= grid.inset + 3
    assert grid.group_tops[0] == grid.inset
    reserved = assert_maximized_work_area(root)
    assert app.titlebar.winfo_ismapped()
    app.titlebar.maximize()
    wait(root, lambda: root.state() == "normal" and not grid.maximized_layout)
    app.gear.invoke()
    manager = app.category_settings
    assert manager.edge.winfo_manager() == "place"
    root.update()
    width_change = 335 - app.sidebar.winfo_width()
    manager.start_width(type("Event", (), {"x_root": 100})())
    manager.drag_width(type("Event", (), {"x_root": 100 + width_change})())
    manager.end_width()
    wait(root, lambda: Settings().category_width == 335)
    assert app.sidebar.winfo_width() == 335
    first = app.category_buttons[("category", title)]
    second = app.category_buttons[("category", "示例分类")]
    x, y = 12, second.winfo_rooty() - first.winfo_rooty() + second.winfo_height() - 3
    pointer(first, "<ButtonPress-1>", 12, 10)
    assert manager.drag, (first.winfo_ismapped(), first.winfo_geometry(), manager.editing, grid.canvas.grab_current())
    pointer(first, "<B1-Motion>", x, y, 256)
    assert manager.ghost, (x, y, first.winfo_geometry(), second.winfo_geometry(), manager.drag)
    wait(root, lambda: manager.ghost is not None and manager.ghost.winfo_ismapped() and manager.lift > .7)
    assert manager.marker.winfo_ismapped()
    capture(root, "lora-category-drag.png")
    pointer(first, "<ButtonRelease-1>", x, y)
    assert list(Settings().categories)[0] == "示例分类" and manager.ghost is None
    assert grid.groups[0] == ("示例分类", 2)
    root.update()
    index = next(i for i, folder in enumerate(grid.photos) if folder.path == uncategorized)
    grid.ensure_visible(index)
    px, py = grid.card_position(index)
    px, py = px + 30, round(py + 30 - grid.canvas.canvasy(0))
    pointer(grid.canvas, "<ButtonPress-1>", px, py)
    pointer(grid.canvas, "<B1-Motion>", px + 90, py - 20, 256)
    wait(root, lambda: manager.folder_ghost is not None and manager.folder_ghost.winfo_ismapped())
    assert grid.dragged
    capture(root, "folder-card-lift.png")
    pointer(grid.canvas, "<ButtonRelease-1>", px + 90, py - 20)
    assert manager.folder_ghost is None
    app.gear.invoke()
    assert not manager.edge.winfo_manager()
    app.filter_category(("category", "示例分类"))
    assert {folder.path for folder in grid.photos} == {source, secondary}
    app.filter_category(("uncategorized", ""))
    assert [folder.path for folder in grid.photos] == [uncategorized]
    app.filter_category(("all", ""))
    app.open_folder(uncategorized)
    wait(root, lambda: len(app.gallery.photos) == 3)
    assert {photo.kind for photo in app.gallery.photos} == {"image", "gif", "audio"}
    app.gallery.set_selection(next(i for i, photo in enumerate(app.gallery.photos) if photo.path == animated))
    app.gif_button.invoke()
    wait(root, lambda: app.gif_playback and app.gif_playback.index >= 2 and app.preview_tk is not None)
    app.gallery.set_selection(next(i for i, photo in enumerate(app.gallery.photos) if photo.path == audio))
    assert app.gif_playback is None and app.open_button.cget("text") == "播放音频"
    with patch.object(app, "play_media") as play:
        app.open_button.invoke()
        assert play.call_args.args[0].path == audio
    app.show_home()
    app.open_tags(secondary)
    wait(root, lambda: app.tag_editor is not None and not app.tag_editor.busy)
    assert app.tag_editor.frame.winfo_ismapped() and not app.home.winfo_ismapped()
    app.tag_editor.maximize_button.invoke()
    wait(root, lambda: app.tag_editor.maximize_button.cget("text").startswith("还原"))
    assert_maximized_work_area(root)
    root.event_generate("<F11>")
    wait(root, lambda: not app.maximized and app.tag_editor.maximize_button.cget("text").startswith("最大化"))
    app.back_page()
    root.update()
    assert app.home.winfo_ismapped() and app.tag_editor is None

    app.open_folder(source)
    assert not app.preview.bind("<Double-Button-1>")
    assert app.p["selection"] != app.p["active"] and app.prompt_text[0].cget("selectforeground") == "#ffffff"
    app.tag_button.invoke()
    tags = app.tag_editor
    wait(root, lambda: not tags.busy and len(tags.gallery.photos) == 4 and tags.preview is not None)
    assert tags.frame.master is app.pages and not app.detail.winfo_ismapped()
    assert not tuple(widgets(root, tk.Toplevel))
    assert tags.current == a.with_suffix(".txt")
    assert tags.counts["blue"] == 2 and tags.counts["blue sky"] == 1
    assert split_tags(tags.text.get("1.0", "end-1c")) == ("blue", "CAT", "blue", "角色")
    assert d.with_suffix(".txt") in tags.errors
    tags.include.set("blue")
    tags.apply_filter()
    assert [photo.path for photo in tags.gallery.photos] == [a]
    tags.clear_filter()
    tags.caption_filter.set("缺少 TXT")
    tags.apply_filter()
    assert [photo.path for photo in tags.gallery.photos] == [c]
    tags.text.insert("1.0", "character, pose")
    wait(root, lambda: c.with_suffix(".txt") in tags.dirty)
    assert not c.with_suffix(".txt").exists()
    tags.save_button.invoke()
    wait(root, lambda: not tags.busy)
    assert c.with_suffix(".txt").read_text(encoding="utf-8") == "character, pose"
    assert not tags.gallery.photos
    tags.clear_filter()
    tags.include.set("blue, dog")
    tags.match.set("任一匹配")
    tags.apply_filter()
    assert {photo.path for photo in tags.gallery.photos} == {a, b}

    def batch(operation, value="", original="", order="字母 A–Z"):
        tags.batch_button.invoke()
        panel = tags.batch_panel
        assert panel is not None and not tuple(widgets(root, tk.Toplevel))
        combos = list(widgets(panel, ttk.Combobox))
        combos[1].set(operation)
        root.update()
        fields = list(widgets(panel, ttk.Entry))
        fields = [field for field in fields if not isinstance(field, ttk.Combobox)]
        if operation == "按顺序排列":
            list(widgets(panel, ttk.Combobox))[-1].set(order)
        elif original:
            fields[0].insert(0, original)
            fields[1].insert(0, value)
        else:
            fields[0].insert(0, value)
        button(panel, "应用").invoke()
        assert tags.batch_panel is None

    batch("插入到开头", "trigger, blue")
    assert tags.tags[a.with_suffix(".txt")][:2] == ("trigger", "blue")
    assert tags.tags[b.with_suffix(".txt")][:2] == ("trigger", "blue")
    batch("替换或删除", "azure, canine", "blue, dog")
    assert tags.tags[b.with_suffix(".txt")] == ("trigger", "azure", "blue sky", "canine")
    tags.clear_filter()
    batch("按顺序排列", order="频率 ↓")
    assert tags.tags[a.with_suffix(".txt")][:2] == ("azure", "azure")
    tags.sort.set("字母 A–Z")
    tags.refresh_stats()
    words = [tags.table.item(row, "text") for row in tags.table.get_children()]
    assert words == sorted(words, key=lambda tag: (tag.casefold(), tag))
    capture(root, "lora-tags-dark.png")
    root.geometry("960x655")
    app.settings.theme = "light"
    app.apply_theme()
    wait(root, lambda: all(tags.gallery.cache.get(tags.gallery.thumbnail_key(photo)) is not None
                           for photo in tags.gallery.photos) and tags.gallery.draw_job is None)
    capture(root, "lora-tags-light.png")
    tags.batch_button.invoke()
    capture(root, "lora-tags-batch.png")
    app.escape(None)
    assert tags.batch_panel is None and app.tag_editor is tags
    app.editor_shortcut(None, "export")
    wait(root, lambda: not tags.busy)
    assert b.with_suffix(".txt").read_text(encoding="utf-8").startswith("azure, trigger")
    _, originals, _ = read_captions(tags.photos)
    b.with_suffix(".txt").write_text("external", encoding="utf-8")
    saved, errors = write_captions({b.with_suffix(".txt"): (originals[b.with_suffix(".txt")], ("changed",))})
    assert not saved and errors and b.with_suffix(".txt").read_text(encoding="utf-8") == "external"
    assert app.leave_tags()
    root.geometry("1430x870")
    root.update()
    assert app.detail.winfo_ismapped() and not tags.frame.winfo_exists()

    app.gallery.set_selection(0)
    app.edit_button.invoke()
    wait(root, lambda: app.editor is not None)
    editor: Editor = app.editor
    editor.set_mode("crop")
    assert not any(widget.cget("text") == "满图选框" for widget in widgets(editor.context, ttk.Button))
    with detector:
        button(editor.context, "人物抠图").invoke()
        wait(root, lambda: editor.person_request is None and editor.layers[0].subject is not None)
    layer = editor.layers[0]
    assert layer.crop == (0, 0, 120, 90) and editor.mode == "cutout"
    assert layer.subject.alpha.tobytes() == expected_mask.tobytes()
    alpha = layer_image(layer).getchannel("A")
    assert alpha.getpixel((5, 5)) == 0 and alpha.getextrema() == (0, 255)
    assert alpha.crop(alpha.getbbox()).getextrema() == (0, 255)
    wait(root, lambda: editor.render_job is None and bool(editor.canvas.find_withtag("transparency")))
    capture(root, "lora-cutout.png")

    def brush_at(x, y):
        pointer(editor.canvas, "<ButtonPress-1>", *map(round, editor.surface(x + .5, y + .5)))
        pointer(editor.canvas, "<ButtonRelease-1>", *map(round, editor.surface(x + .5, y + .5)))

    editor.mask_brush.set(5)
    button(editor.context, "恢复人物").invoke()
    pointer(editor.canvas, "<ButtonPress-1>", *map(round, editor.surface(5.5, 5.5)))
    wait(root, lambda: editor.drag and "patch_box" in editor.drag)
    display = editor.drag["display"]
    pointer(editor.canvas, "<B1-Motion>", *map(round, editor.surface(7.5, 5.5)), 256)
    wait(root, lambda: editor.drag["count"] > 1)
    x1, y1, x2, y2 = editor.drag["patch_box"]
    assert editor.drag["display"] is display and (x2 - x1) * (y2 - y1) < display.width() * display.height() / 4
    pointer(editor.canvas, "<ButtonRelease-1>", *map(round, editor.surface(7.5, 5.5)))
    assert layer_image(editor.layers[0]).getchannel("A").getpixel((5, 5)) == 255
    editor.undo()
    assert layer_image(editor.layers[0]).getchannel("A").tobytes() == alpha.tobytes()
    foreground = next((x, y) for y in range(30, 75) for x in range(40, 85) if alpha.getpixel((x, y)) == 255)
    button(editor.context, "擦除背景").invoke()
    brush_at(*foreground)
    edited_alpha = layer_image(editor.layers[0]).getchannel("A")
    assert edited_alpha.getpixel(foreground) == 0
    editor.mask_overlay.set(True)
    editor.schedule_render()
    wait(root, lambda: editor.render_job is None)
    capture(root, "lora-cutout-overlay.png")
    assert layer_image(editor.layers[0], show_removed=True).getchannel("A").getpixel((5, 5)) == 255
    cutout = path / "人物抠图.png"
    with patch("editor.filedialog.asksaveasfilename", return_value=str(cutout)) as picker:
        editor.export()
        wait(root, lambda: not editor.exporting)
    assert {kind for kind, _ in picker.call_args.kwargs["filetypes"]} == {"PNG", "WebP"}
    with Image.open(cutout) as output:
        assert output.size == photo.size and output.getchannel("A").tobytes() == edited_alpha.tobytes()
    with Image.open(a) as original:
        assert original.getchannel("A").getextrema() == (255, 255)
    button(editor.context, "完成").invoke()
    editor.undo()
    editor.undo()
    assert editor.layers[0].subject is None and editor.layers[0].crop == (0, 0, 120, 90)
    editor.trim_pixels()
    dialog = next(child for child in root.winfo_children() if isinstance(child, tk.Toplevel))
    for entry, value in zip(widgets(dialog, ttk.Entry), (7, 4, 9, 5)):
        entry.delete(0, "end")
        entry.insert(0, str(value))
    button(dialog, "预览裁剪").invoke()
    assert crop_in_source(editor.layers[0], editor.crop_rect) == (7, 4, 111, 85)
    editor.apply_crop()
    editor.resize_pixels()
    dialog = next(child for child in root.winfo_children() if isinstance(child, tk.Toplevel))
    for entry, value in zip(widgets(dialog, ttk.Entry), (208, 162)):
        entry.delete(0, "end")
        entry.insert(0, str(value))
    button(dialog, "应用尺寸").invoke()
    layer = editor.layers[0]
    assert (layer.width, layer.height) == (208, 162)
    editor.crop_ratio.set("4:5")
    editor.retune_crop(create=True)
    l, t, r, b_ = editor.crop_rect
    assert abs((r - l) / (b_ - t) - .8) < 1e-8
    source_box = (10, 7, 90, 75)
    editor.preview_pixel_crop(layer, source_box)
    assert crop_in_source(layer, crop_on_canvas(layer, source_box)) == source_box
    editor.apply_crop()
    assert editor.layers[0].crop == source_box
    output = path / "素材_edit.png"
    export_image(editor.layers, output, (0, 0, 0, 0), True, copy_caption=True)
    assert output.with_suffix(".txt").read_bytes() == a.with_suffix(".txt").read_bytes()
    assert load_layer(output).source.size == (160, 136)
    if failures:
        raise failures[0][1]
    print(f"Windows monitor reserves {reserved} pixels below the maximized work area.")
    with patch("editor.messagebox.askyesno", return_value=True):
        app.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=BASE / ".build") as folder:
        run(Path(folder), Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print("Passed: folder lift and resize, six-column layout, GIF playback, tag editing, brush patches, and transparent export.")
