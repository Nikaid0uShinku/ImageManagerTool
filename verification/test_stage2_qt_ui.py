"""Exercise and capture the Qt workspace using an isolated, offline test library."""

import json
import os
import socket
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_SCALE_FACTOR", "1")

from PIL import Image, ImageDraw, ImageOps, PngImagePlugin
from PySide6.QtCore import QEvent, QFile, QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QDragEnterEvent, QDropEvent, QIcon, QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QColorDialog, QDialog, QDialogButtonBox, QFileDialog,
                               QInputDialog, QListView, QMenu, QMessageBox, QPushButton, QToolButton, QTreeView)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tagger_engine import ANIMETIMM_EVA02, PIXAI_V1, BatchResult
from library import Settings, normalized
from media import media_kind
from metadata import load_generation
from model_download import DownloadProgress
from editor import Eraser, Mosaic, Stroke, TextMark, layer_image
from qt_ui.dialogs import ask_item, choose_save_file, prepare_dialog
from qt_ui.gallery_picker import GalleryMenu, ImageChoices
from qt_ui.library_motion import SlideTransition
from qt_ui.main_window import MainWindow, SettingsDialog
from qt_ui.theme import SKIN_ORDER, SkinReveal, ThemeReveal, palette_for
from qt_ui.widgets import make_mime, select
from test_stage1_backend import graph, mock_server

SCREENSHOTS = Path(os.environ.get("IMAGE_MANAGER_TEST_SCREENSHOTS") or ROOT / ".build" / "qt_screenshots")
WINDOWS_IMAGES = Path(os.environ.get("WINDIR", "C:/Windows")) / "Web"


def photo(path, backdrop, size=(680, 470), *, tone=0, **metadata):
    source = WINDOWS_IMAGES / backdrop
    if source.is_file():
        with Image.open(source) as image:
            image = ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS)
    else:
        # Landscape fixtures remain available on minimal Windows installations.
        choices = (
            ("#254B6E", "#F2AB7F", "#254052", "#13263E"),
            ("#251E42", "#EFB858", "#53627B", "#192442"),
            ("#143A50", "#88DAE4", "#2C6679", "#15394A"),
            ("#513B52", "#E193AA", "#A2516B", "#422C44"),
        )
        sky, horizon, back, front = choices[tone % len(choices)]
        image = ImageOps.colorize(Image.linear_gradient("L").resize(size), sky, horizon)
        draw = ImageDraw.Draw(image)
        w, h = size
        draw.ellipse((w * .61, h * .22, w * .74, h * .35), fill="#FFF4D6")
        draw.polygon(((0, h * .63), (w * .24, h * .35), (w * .4, h * .54), (w * .6, h * .39),
                      (w * .82, h * .62), (w, h * .45), (w, h), (0, h)), fill=back)
        draw.polygon(((0, h * .8), (w * .2, h * .62), (w * .43, h * .78),
                      (w * .64, h * .51), (w, h * .83), (w, h), (0, h)), fill=front)
    info = PngImagePlugin.PngInfo()
    for name, value in metadata.items():
        info.add_text(name, value if isinstance(value, str) else json.dumps(value))
    image.save(path, pnginfo=info, compress_level=2)
    return path


def fixtures(root):
    root.mkdir()
    coast = root / "海岸光线"
    coast.mkdir()
    night = root / "深空实验"
    night.mkdir()
    api = graph("studio-xl.safetensors", "sunny coastline, (ocean reflection:1.2), crisp sandstone")
    workflow = {"nodes": [], "extra": {"title": "海岸曝光测试"}}
    hero = photo(coast / "01 - 海岸晨光.png", "Wallpaper/Theme1/img1.jpg", (660, 890), prompt=api, workflow=workflow)
    hero.with_suffix(".txt").write_text("coastal study, ocean, blue sky, reflections, sandstone, natural light", encoding="utf-8")
    params = ("sunny coastline, <lora:style.safetensors:0.75:0.5>, cliff, ocean\n"
              "Negative prompt: mist\nSteps: 20, Sampler: euler, Schedule type: Karras, CFG scale: 5, "
              "Seed: 2413, Model: studio-xl.safetensors")
    cave = photo(coast / "02 - 岩洞观景.png", "Screen/img100.jpg", parameters=params)
    cave.with_suffix(".txt").write_text("ocean, rock arch, overcast", encoding="utf-8")
    underwater = photo(coast / "03 - 水下光束.png", "Wallpaper/Theme1/img2.jpg", parameters=params)
    underwater.with_suffix(".txt").write_text("ocean, swimmer, sun rays", encoding="utf-8")
    alternate = photo(coast / "04 - 冰川岩脉.png", "Wallpaper/Theme1/img3.jpg", workflow=workflow)
    frames = [Image.new("RGB", (84, 65), color) for color in ("#103951", "#548FAD", "#326480")]
    gif = coast / "05 - 曝光循环.gif"
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=150, loop=0)
    astro = photo(night / "01 - 银心余晖.png", "Wallpaper/Theme1/img4.jpg", prompt=graph("night-xl.safetensors", "milky way"))
    blue = photo(night / "02 - 蓝冰峡谷.png", "Screen/img102.jpg")
    folders = (
        ("山地航线", "云海地平线", "Screen/img104.jpg"),
        ("晨间植物", "林间新叶", "Wallpaper/Theme2/img12.jpg"),
        ("微距色彩", "墙边野花", "Wallpaper/Theme2/img9.jpg"),
        ("暖调试片", "郁金香", "Wallpaper/Theme2/img10.jpg"),
        ("花房记录", "垂枝花序", "Wallpaper/Theme2/img11.jpg"),
        ("边缘构图", "花瓣透视", "Wallpaper/Theme2/img8.jpg"),
        ("冷色漫游", "红叶逆光", "Wallpaper/Theme2/img7.jpg"),
    )
    for i, (name, filename, wallpaper) in enumerate(folders):
        folder = root / name
        folder.mkdir()
        photo(folder / (filename + ".png"), wallpaper, tone=i)
        photo(folder / (filename + " · 局部.png"), wallpaper, (510, 465), tone=i)
    photo(root / "光影手记.png", "Wallpaper/Theme1/img13.jpg")
    return hero, cave, underwater, alternate, astro, blue, gif, api, workflow


class QtAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setApplicationName("Studio GUI Verification")
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        temporary = TemporaryDirectory(prefix="image-manager-qt-test-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "创作图库"
        (self.hero, self.cave, self.underwater, self.alternate, self.astro, self.blue,
         self.gif, self.api, self.workflow) = fixtures(self.root)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"IMAGE_MANAGER_DATA": str(self.base / "data")}).start()
        self.exceptions = []
        patch.object(sys, "excepthook", side_effect=lambda *exc: self.exceptions.append(exc)).start()
        self.settings = Settings()
        self.settings.roots = [str(self.root)]
        self.settings.save()
        self.window = MainWindow()
        self.addCleanup(self.close_window)
        self.window.resize(1440, 900)
        self.window.show()
        QTest.qWait(30)
        self.ready(lambda: self.window.index_stats is not None, "initial SQLite index")
        self.ready(lambda: not self.window.search_view.pending and self.window.search_view.model.count() > 1,
                   "SQLite facets and initial results")
        SCREENSHOTS.mkdir(parents=True, exist_ok=True)

    def close_window(self):
        self.window.tagger.drafts.clear()
        for dialog in self.window.findChildren(QDialog):
            dialog.close()
        self.window.close()
        self.ready(lambda: self.window.closed_ready and not self.window.isVisible(), "worker shutdown")

    def ready(self, condition, description, timeout=30):
        deadline = time.monotonic() + timeout
        while not condition():
            if self.exceptions:
                raise self.exceptions[0][1]
            if time.monotonic() >= deadline:
                self.fail(f"Timed out waiting for {description}. Index status: {self.window.index_label.toolTip()}")
            QTest.qWait(15)
        if self.exceptions:
            raise self.exceptions[0][1]

    def shot(self, name):
        self.window.clear_notice()
        QTest.qWait(110)
        self.ready(lambda: not self.window.thumbs.pending, "visible thumbnails")
        QTest.qWait(55)
        self.assertEqual((self.window.width(), self.window.height()), (1440, 900))
        capture = self.window.grab().toImage()
        if capture.devicePixelRatio() != 1:
            capture = capture.scaled(1440, 900, mode=Qt.TransformationMode.SmoothTransformation)
            capture.setDevicePixelRatio(1)
        self.assertEqual((capture.width(), capture.height()), (1440, 900))
        self.assertTrue(capture.save(str(SCREENSHOTS / (name + ".png")), "PNG"))

    def click_card(self, cards, path, repeat=False):
        self.assertTrue(cards.focus_path(path))
        QTest.qWait(45)
        rect = cards.visualRect(cards.currentIndex())
        self.assertTrue(rect.isValid() and cards.viewport().rect().contains(rect.center()), str(path))
        QTest.mouseClick(cards.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        if repeat:
            QTest.mouseDClick(cards.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())

    def move_pointer(self, widget, point, *, buttons=Qt.MouseButton.NoButton,
                     modifiers=Qt.KeyboardModifier.NoModifier):
        # On Windows QTest.mouseMove can position the hardware cursor without delivering a widget event.
        if isinstance(widget, QMenu):
            QTest.mouseMove(widget, point)
        move = QMouseEvent(QEvent.Type.MouseMove, QPointF(point), QPointF(widget.mapToGlobal(point)),
                           Qt.MouseButton.NoButton, buttons, modifiers)
        QApplication.sendEvent(widget, move)

    def dismiss(self, text):
        boxes = [box for box in self.window.findChildren(QMessageBox) if box.isVisible()]
        self.assertTrue(boxes, text)
        self.assertIn(text, boxes[-1].text())
        QTest.mouseClick(boxes[-1].button(QMessageBox.StandardButton.Ok), Qt.MouseButton.LeftButton)

    def drop(self, target, kind, data, pos=QPointF(25, 25)):
        mime = make_mime(kind, data)
        action, mouse, modifiers = Qt.DropAction.CopyAction, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        enter = QDragEnterEvent(pos, action, mime, mouse, modifiers)
        QApplication.sendEvent(target, enter)
        self.assertTrue(enter.isAccepted())
        dropped = QDropEvent(pos, action, mime, mouse, modifiers)
        QApplication.sendEvent(target, dropped)
        self.assertTrue(dropped.isAccepted())

    def test_studio_workflows_and_screenshots(self):
        w = self.window
        self.assertGreaterEqual(w.index_stats["added"], 20)
        self.assertFalse(w.index_stats["errors"])
        self.check_library()
        self.check_search()
        self.check_comfy()
        self.check_xy()
        self.check_tagger()
        self.check_editor()
        self.check_persistence()
        self.check_trash()
        self.assertFalse(self.exceptions)

    def check_library(self):
        w, view = self.window, self.window.library_view
        self.check_dialogs()
        with patch("qt_ui.library_view.ask_text", return_value=("本周精选", True)):
            view.create_category()
        coast, night = self.hero.parent, self.astro.parent
        self.drop(view.category_box.itemAt(2).widget(), "folders", [str(coast), str(night)])
        landing = view.category_rows["本周精选"].landing
        self.assertEqual(landing.state(), landing.State.Running)
        resting = view.category_rows["本周精选"].pos()
        landing.setCurrentTime(50)
        self.assertLess(view.category_rows["本周精选"].landing_effect.offset, 0)
        self.assertEqual(view.category_rows["本周精选"].pos(), resting)
        self.assertEqual(len(view.folder_cards.data_model.entries), 2)
        self.assertEqual(set(w.settings.categories["本周精选"]), {normalized(coast), normalized(night)})
        with patch("qt_ui.library_view.ask_text", return_value=("外景采集", True)):
            view.create_category()
        view.assign([coast, self.root / "冷色漫游", self.root / "山地航线"], "外景采集")
        view.choose_category(None)
        self.assertEqual(view.folder_count, 10)
        self.assertEqual([cards.data_model.rowCount() for cards in view.folder_views], [2, 3, 6])
        first, second, _ = view.folder_views
        QTest.qWait(50)
        click = lambda cards, i, modifier: QTest.mouseClick(
            cards.viewport(), Qt.MouseButton.LeftButton, modifier, cards.visualRect(cards.data_model.index(i)).center())
        click(first, 0, Qt.KeyboardModifier.NoModifier)
        click(first, 1, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(set(first.selected_paths()), {coast, night})
        click(second, 1, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual([len(cards.selected_paths()) for cards in view.folder_views], [1, 2, 0])
        selected = second.data_model.index(1)
        self.check_folder_lift(view, second, selected)
        view.sort_categories("最近修改")
        QTest.qWait(40)
        keys = list(view.category_rows)
        last = keys[-1]
        row = view.category_rows[last]
        old_pos = row.pos()
        self.drop(row, "folders", [str(coast)])
        self.ready(lambda: view.category_rows[last].landing_effect is None, "category settles after assignment")
        self.assertEqual(list(view.category_rows), keys)
        self.assertEqual(view.category_rows[last].pos(), old_pos)
        view.sort_categories("手动排序")
        target = view.category_box.itemAt(2).widget()
        self.drop(target, "category", ["外景采集"], QPointF(15, 2))
        self.assertEqual(list(Settings().categories), ["外景采集", "本周精选"])
        view.set_cover(night, self.blue.name)
        self.assertEqual(next(item for item in w.folders if item.path == night).cover.path, self.blue)
        view.set_cover(night)
        self.assertEqual(next(item for item in w.folders if item.path == night).cover.path, self.astro)
        self.shot("01_library_dark")
        self.check_theme_cover()
        self.assertEqual(Settings().theme, "light")
        self.assertTrue(w.findChild(ThemeReveal).isVisible())
        self.ready(lambda: w.findChild(ThemeReveal) is None, "dark to light reveal")
        self.shot("02_library_light")
        self.check_theme_cover()
        self.assertEqual(Settings().theme, "dark")
        self.assertTrue(w.findChild(ThemeReveal).isVisible())
        self.ready(lambda: w.findChild(ThemeReveal) is None, "light to dark reveal")
        first_frame = []
        def when_folder_changes(_):
            first_frame.append(self.front_cover(view.stack, SlideTransition))
        view.stack.currentChanged.connect(when_folder_changes)
        self.click_card(view.folder_views[0], coast, repeat=True)
        view.stack.currentChanged.disconnect(when_folder_changes)
        self.assertEqual(view.folder, coast)
        self.assertTrue(first_frame and first_frame[-1])
        transition = self.find_slide(view.stack)
        self.assertIsNotNone(transition)
        self.assertEqual(transition.direction, QPoint(1, 0))
        self.assertEqual(transition.background.name().upper(), "#0F1117")
        cards = view.photo_cards
        for row_no, modifiers in ((0, Qt.KeyboardModifier.NoModifier), (2, Qt.KeyboardModifier.ControlModifier)):
            index = cards.data_model.index(row_no)
            QTest.mouseClick(cards.viewport(), Qt.MouseButton.LeftButton, modifiers, pos=cards.visualRect(index).center())
        self.assertEqual(len(cards.selectedIndexes()), 2)
        for row_no, modifiers in ((0, Qt.KeyboardModifier.NoModifier), (2, Qt.KeyboardModifier.ShiftModifier)):
            index = cards.data_model.index(row_no)
            QTest.mouseClick(cards.viewport(), Qt.MouseButton.LeftButton, modifiers, pos=cards.visualRect(index).center())
        self.assertEqual(len(cards.selectedIndexes()), 3)
        QTest.mouseClick(view.select_photos, Qt.MouseButton.LeftButton)
        self.assertEqual(len(cards.selectedIndexes()), cards.data_model.rowCount())
        self.click_card(view.photo_cards, self.hero)
        QTest.keyClick(view.photo_cards, Qt.Key.Key_Space)
        self.assertTrue(view.single)
        self.ready(lambda: view.preview.fade.state() == view.preview.fade.State.Running, "preview fade-in")
        self.ready(lambda: not view.preview.pixmap.isNull() and view.inspector.generation is not None, "hero inspector")
        self.assertEqual(view.folder_title.text(), f"{coast.name} / {self.hero.name}")
        self.assertFalse(view.previous_photo.isVisible())
        self.assertTrue(view.next_photo.isVisible())
        self.assertFalse(w.crumb.isVisible())
        QTest.mouseClick(view.image_only_button, Qt.MouseButton.LeftButton)
        viewer = view.image_viewer
        self.assertTrue(viewer.isVisible() and viewer.isWindow())
        self.assertTrue(viewer.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint)
        self.assertFalse(viewer.previous.isVisible())
        self.assertTrue(w.rail.isVisible() and view.film.isVisible())
        viewer.showMaximized()
        self.assertTrue(viewer.isMaximized())
        QTest.mouseClick(viewer.next, Qt.MouseButton.LeftButton)
        self.assertNotEqual(viewer.preview.path, self.hero)
        self.assertEqual(view.path, self.hero)
        viewed = viewer.preview.path
        QTest.keyClick(viewer, Qt.Key.Key_Escape)
        self.assertIsNone(view.image_viewer)
        self.assertEqual(view.path, viewed)
        self.assertEqual(view.preview.path, viewed)
        self.assertEqual(view.photo_cards.current_entry().path, viewed)
        self.assertTrue(view.photo_cards.focus_path(self.hero))
        QTest.mouseClick(view.back, Qt.MouseButton.LeftButton)
        self.assertFalse(view.single)
        self.assertEqual(view.folder, coast)
        self.assertEqual(view.path, self.hero)
        self.assertEqual(view.folder_title.text(), coast.name)
        view.set_single(True)
        QTest.mouseDClick(view.preview, Qt.MouseButton.LeftButton)
        self.assertFalse(view.preview.fit)
        QTest.mouseDClick(view.preview, Qt.MouseButton.LeftButton)
        self.assertTrue(view.preview.fit)
        view.film.setFocus()
        QTest.mouseClick(view.next_photo, Qt.MouseButton.LeftButton)
        self.assertNotEqual(view.path, self.hero)
        QTest.keyClick(view.film, Qt.Key.Key_Left)
        self.assertEqual(view.path, self.hero)
        for key, field_name, value in ((Qt.Key.Key_P, "flag", "pick"), (Qt.Key.Key_X, "flag", "reject"),
                                       (Qt.Key.Key_U, "flag", ""), (Qt.Key.Key_P, "flag", "pick")):
            QTest.keyClick(view.film, key)
            self.ready(lambda: w.index.get_record(self.hero)[field_name] == value, f"{field_name} {value}")
        self.click_card(view.film, self.gif)
        self.assertEqual(media_kind(view.path), "gif")
        QTest.mouseClick(view.gif, Qt.MouseButton.LeftButton)
        self.assertEqual(view.gif.text(), "暂停 GIF")
        self.ready(lambda: view.preview.movie.currentFrameNumber() >= 1, "animated GIF frame")
        QTest.mouseClick(view.gif, Qt.MouseButton.LeftButton)
        self.assertEqual(view.gif.text(), "播放 GIF")
        self.click_card(view.film, self.hero)
        self.ready(lambda: view.inspector.generation is not None and not view.preview.pixmap.isNull(), "hero reload")
        self.assertEqual(view.inspector.values["种子"].text(), "18446744073709551612")
        self.assertIn("style.safetensors", view.inspector.lora_box.itemAt(0).widget().toolTip())
        self.shot("03_detail_inspector_dark")
        QTest.mouseClick(w.studio_button, Qt.MouseButton.LeftButton)
        self.assertIsNone(view.folder)
        self.assertIsNone(view.category)
        w.locate_in_library(self.hero)
        view.set_single(True)
        self.ready(lambda: view.inspector.generation is not None, "reopened image inspector")

    def test_settings_directory_dialogs_follow_skin(self):
        window = self.window
        folder = self.base / "空目录"
        folder.mkdir()
        for skin in SKIN_ORDER:
            for mode in ("dark", "light"):
                window.settings.skin, window.settings.theme = skin, mode
                window.apply_theme()
                settings = prepare_dialog(SettingsDialog(window))
                settings.show()
                try:
                    self.check_settings_directory(settings.add, "添加图库根目录", folder, skin, mode)
                    self.check_settings_directory(settings.select_models, "选择模型目录", folder, skin, mode)
                    self.check_directory_delete(settings, folder)
                finally:
                    settings.close()
                    settings.deleteLater()

    def check_settings_directory(self, action, title, folder, skin, mode):
        with self.subTest(dialog=title, skin=skin, theme=mode):
            checked = []
            palette = palette_for(skin, mode)

            def inspect():
                dialog = QApplication.activeModalWidget()
                try:
                    self.assertIsInstance(dialog, QFileDialog)
                    self.assertEqual(dialog.windowTitle(), title)
                    dialog.setDirectory(str(folder))
                    for view_mode, view_type, name in (
                        (QFileDialog.ViewMode.List, QListView, "listView"),
                        (QFileDialog.ViewMode.Detail, QTreeView, "treeView"),
                    ):
                        dialog.setViewMode(view_mode)
                        view = dialog.findChild(view_type, name)
                        self.assertTrue(view.isVisible())
                        image = view.viewport().grab().toImage()
                        self.assertEqual(image.pixelColor(image.width() // 2, image.height() // 2).name(),
                                         palette.well.lower())
                    sidebar = dialog.findChild(QListView, "sidebar").viewport().grab().toImage()
                    self.assertEqual(sidebar.pixelColor(sidebar.width() // 2, sidebar.height() - 5).name(),
                                     palette.well.lower())
                    header = view.header().grab().toImage()
                    self.assertEqual(header.pixelColor(header.width() - 10, 4).name(), palette.panel.lower())
                    for name in ("backButton", "forwardButton", "toParentButton"):
                        button = dialog.findChild(QToolButton, name)
                        for icon_mode, tone in ((QIcon.Mode.Normal, palette.text), (QIcon.Mode.Disabled, palette.muted)):
                            icon_image = button.icon().pixmap(button.iconSize(), icon_mode).toImage()
                            center = icon_image.pixelColor(icon_image.width() // 2, icon_image.height() // 2)
                            difference = max(abs(actual - expected) for actual, expected in
                                             zip(center.getRgb()[:3], QColor(tone).getRgb()[:3]))
                            self.assertLessEqual(difference, 1)
                    checked.append(True)
                finally:
                    if dialog is not None:
                        dialog.reject()

            QTimer.singleShot(35, inspect)
            action()
            if self.exceptions:
                raise self.exceptions[0][1]
            self.assertEqual(checked, [True])

    def check_directory_delete(self, settings, folder):
        target = folder / "待删除"
        target.mkdir(exist_ok=True)
        checked = []

        def inspect_confirmation():
            message = QApplication.activeModalWidget()
            self.assertIsInstance(message, QMessageBox)
            self.assertIsInstance(message.parentWidget(), QFileDialog)
            no = message.button(QMessageBox.StandardButton.No)
            try:
                self.assertEqual(message.property("studioSkin"), self.window.settings.skin)
                self.assertEqual(message.property("studioTheme"), self.window.settings.theme)
                yes = message.button(QMessageBox.StandardButton.Yes)
                self.assertEqual((yes.property("role"), no.property("role")), (None, "cancel"))
                self.assertEqual(message.defaultButton(), no)
                checked.append(True)
            finally:
                no.click()

        def choose_delete():
            menu = QApplication.activePopupWidget()
            self.assertIsInstance(menu, QMenu)
            try:
                delete = next(action for action in menu.actions() if action.objectName() == "qt_delete_action")
                QTimer.singleShot(25, inspect_confirmation)
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(delete).center())
            finally:
                if menu.isVisible():
                    menu.close()

        def inspect_directory():
            dialog = QApplication.activeModalWidget()
            self.assertIsInstance(dialog, QFileDialog)
            try:
                dialog.setViewMode(QFileDialog.ViewMode.List)
                dialog.setDirectory(str(folder))
                view = dialog.findChild(QListView, "listView")
                self.ready(lambda: view.model().rowCount(view.rootIndex()) == 1, "deletable folder")
                index = view.model().index(0, 0, view.rootIndex())
                view.setCurrentIndex(index)
                point = view.visualRect(index).center()
                QTimer.singleShot(25, choose_delete)
                event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, view.viewport().mapToGlobal(point))
                QApplication.sendEvent(view.viewport(), event)
                self.ready(lambda: checked, "themed folder deletion prompt")
            finally:
                dialog.reject()

        QTimer.singleShot(35, inspect_directory)
        settings.add()
        if self.exceptions:
            raise self.exceptions[0][1]
        self.assertEqual(checked, [True])
        self.assertTrue(target.is_dir())
        target.rmdir()

    def check_dialogs(self):
        w, view = self.window, self.window.library_view
        def cancel_dialog(action, dialog_type, title):
            checked = []
            def inspect():
                dialog = QApplication.activeModalWidget()
                try:
                    self.assertIsInstance(dialog, dialog_type)
                    self.assertEqual(dialog.windowTitle(), title)
                    self.assertEqual(dialog.property("studioTheme"), w.settings.theme)
                    box = dialog.findChild(QDialogButtonBox)
                    cancel = box.button(QDialogButtonBox.StandardButton.Cancel)
                    self.assertEqual(cancel.property("role"), "cancel")
                    image = cancel.grab().toImage()
                    self.assertIn(image.pixelColor(7, image.height() // 2).name().upper(), ("#285EA8", "#3472C3"))
                    checked.append(True)
                    cancel.click()
                finally:
                    if dialog is not None and dialog.isVisible():
                        dialog.reject()
            QTimer.singleShot(35, inspect)
            action()
            self.assertEqual(checked, [True])

        cancel_dialog(view.create_category, QInputDialog, "新建分类")
        view.create_category("取消测试")
        cancel_dialog(lambda: view.remove_category("取消测试"), QMessageBox, "删除分类")
        self.assertIn("取消测试", w.settings.categories)
        w.settings.categories.pop("取消测试")
        view.choose_category(None)
        cancel_dialog(w.add_root, QFileDialog, "添加图库根目录")
        cancel_dialog(lambda: choose_save_file(w, "保存测试", self.base / "save.png", [("PNG (*.png)", ".png")]),
                      QFileDialog, "保存测试")
        cancel_dialog(w.editor.choose_color, QColorDialog, "绘制颜色")
        cancel_dialog(lambda: ask_item(view, "选项测试", "请选择", ["甲", "乙"]), QInputDialog, "选项测试")

    def front_cover(self, anchor, kind):
        cover = next((item for item in anchor.parentWidget().findChildren(kind)
                      if item.anchor is anchor and not item.closed), None)
        if cover is None or not cover.isVisible() or cover.incoming is not None:
            return False
        shown = cover.grab().toImage()
        old = cover.previous.toImage()
        return shown.pixelColor(30, 30) == old.pixelColor(30, 30) and shown.pixelColor(30, 30).alpha() == 255

    def find_slide(self, anchor):
        return next((item for item in anchor.parentWidget().findChildren(SlideTransition)
                     if item.anchor is anchor and not item.closed), None)

    def check_theme_cover(self):
        w = self.window
        from qt_ui import theme
        apply = theme.apply
        states = []
        def inspect(window, mode, skin=None):
            states.append(self.front_cover(w.centralWidget(), ThemeReveal))
            return apply(window, mode, skin)
        with patch.object(theme, "apply", side_effect=inspect):
            QTest.mouseClick(w.theme_button, Qt.MouseButton.LeftButton)
        self.assertEqual(states, [True])

    def test_skin_switch_uses_distinct_reveal_animation(self):
        w = self.window
        from qt_ui import theme
        apply = theme.apply
        states = []

        def inspect(window, mode, skin=None):
            states.append(self.front_cover(w.centralWidget(), SkinReveal))
            return apply(window, mode, skin)

        with patch.object(theme, "apply", side_effect=inspect):
            QTest.mouseClick(w.skin_button, Qt.MouseButton.LeftButton)
        self.assertEqual(states, [True])
        self.assertEqual(Settings().skin, "darkroom")
        cover = w.findChild(SkinReveal)
        assert cover is not None
        self.assertFalse(cover.reverse)
        self.assertIsNone(w.findChild(ThemeReveal))
        self.ready(lambda: cover.incoming is not None, "skin reveal incoming snapshot")
        cover.animation.setCurrentTime(cover.animation.duration() // 2)
        cover.repaint()
        self.ready(lambda: w.findChild(SkinReveal) is None, "studio to darkroom reveal finishes")

        states.clear()
        with patch.object(theme, "apply", side_effect=inspect):
            QTest.mouseClick(w.skin_button, Qt.MouseButton.LeftButton)
        self.assertEqual(states, [True])
        self.assertEqual(Settings().skin, "atelier")
        mid = w.findChild(SkinReveal)
        assert mid is not None
        self.assertFalse(mid.reverse)
        self.ready(lambda: w.findChild(SkinReveal) is None, "darkroom to atelier reveal finishes")

        states.clear()
        with patch.object(theme, "apply", side_effect=inspect):
            QTest.mouseClick(w.skin_button, Qt.MouseButton.LeftButton)
        self.assertEqual(states, [True])
        self.assertEqual(Settings().skin, "studio")
        back = w.findChild(SkinReveal)
        assert back is not None
        self.assertFalse(back.reverse)
        # Rapidly clicking theme mid-skin-transition should cleanly supersede SkinReveal with ThemeReveal.
        QTest.mouseClick(w.theme_button, Qt.MouseButton.LeftButton)
        self.assertTrue(back.closed)
        self.assertFalse(back.isVisible())
        self.assertIsNotNone(w.findChild(ThemeReveal))
        self.ready(lambda: w.findChild(SkinReveal) is None and w.findChild(ThemeReveal) is None,
                   "superseded theme reveal finishes")

    def test_compare_dialog_zoom_pan_and_live_theme(self):
        from PySide6.QtGui import QWheelEvent
        from qt_ui.compare_view import CompareDialog

        w = self.window
        dialog = CompareDialog(w, w, [self.hero, self.cave])
        dialog.show()
        try:
            self.ready(lambda: all(w.thumbs.pixmap(key) is not None for key in dialog.canvas.keys),
                       "compare images loaded")
            canvas = dialog.canvas
            self.assertEqual(canvas.zoom, 1.0)
            pos = QPointF(canvas.rect().center())
            wheel = QWheelEvent(
                pos, QPointF(canvas.mapToGlobal(pos.toPoint())),
                QPoint(0, 0), QPoint(0, 120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QApplication.sendEvent(canvas, wheel)
            self.assertGreater(canvas.zoom, 1.1)
            self.assertNotEqual(dialog.reset_button.text(), "100%")

            # Middle-button drag pans both views together
            before_pan = QPointF(canvas.pan)
            press = QMouseEvent(
                QEvent.Type.MouseButtonPress, pos, QPointF(canvas.mapToGlobal(pos.toPoint())),
                Qt.MouseButton.MiddleButton, Qt.MouseButton.MiddleButton, Qt.KeyboardModifier.NoModifier,
            )
            moved = pos + QPointF(40, 20)
            move = QMouseEvent(
                QEvent.Type.MouseMove, moved, QPointF(canvas.mapToGlobal(moved.toPoint())),
                Qt.MouseButton.NoButton, Qt.MouseButton.MiddleButton, Qt.KeyboardModifier.NoModifier,
            )
            release = QMouseEvent(
                QEvent.Type.MouseButtonRelease, moved, QPointF(canvas.mapToGlobal(moved.toPoint())),
                Qt.MouseButton.MiddleButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(canvas, press)
            QApplication.sendEvent(canvas, move)
            QApplication.sendEvent(canvas, release)
            self.assertGreater(canvas.pan.x(), before_pan.x())
            self.assertGreater(canvas.pan.y(), before_pan.y())

            # Double-click resets zoom and pan
            QTest.mouseClick(dialog.reset_button, Qt.MouseButton.LeftButton)
            self.assertEqual(canvas.zoom, 1.0)
            self.assertEqual(canvas.pan, QPointF(0.0, 0.0))

            # Live skin/theme switching propagates immediately to open CompareDialog
            w.settings.skin = "atelier"
            w.settings.theme = "light"
            w.apply_theme()
            self.assertEqual(dialog.property("studioSkin"), "atelier")
            self.assertEqual(dialog.property("studioTheme"), "light")
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_rename_dialog_validates_all_items_and_syncs_editor_and_viewer(self):
        from qt_ui.image_actions import rename_template
        from PySide6.QtWidgets import QLineEdit, QListWidget

        w = self.window
        # Build 10 images where the 10th item triggers a collision if using a conflicting template
        folder = self.base / "batch_check"
        folder.mkdir()
        from PIL import Image as PilImage
        files = []
        for idx in range(1, 11):
            p = folder / f"img_{idx:02d}.png"
            PilImage.new("RGB", (64, 64), (idx * 20, 40, 80)).save(p)
            files.append(p)
        # Pre-create a conflicting target matching item #10 under "{stem}_dup"
        conflict = folder / "img_10_dup.png"
        PilImage.new("RGB", (64, 64), (0, 0, 0)).save(conflict)

        seen = {}
        def inspect_dialog():
            dlg = next((d for d in QApplication.topLevelWidgets()
                        if isinstance(d, QDialog) and d.windowTitle() == "批量按模板重命名"), None)
            if dlg is None:
                return
            preview = dlg.findChild(QListWidget)
            line = dlg.findChild(QLineEdit)
            assert preview is not None and line is not None
            apply_btn = next(b for b in dlg.findChildren(QPushButton) if b.text() == "重命名")
            seen["initial_count"] = preview.count()
            seen["initial_enabled"] = apply_btn.isEnabled()
            line.setText("{stem}_dup")
            seen["conflict_count"] = preview.count()
            seen["conflict_enabled"] = apply_btn.isEnabled()
            dlg.reject()

        QTimer.singleShot(80, inspect_dialog)
        rename_template(w, files)
        self.assertEqual(seen.get("initial_count"), 10)
        self.assertTrue(seen.get("initial_enabled"))
        self.assertEqual(seen.get("conflict_count"), 10)
        self.assertFalse(seen.get("conflict_enabled"))

        # Verify editor.remap_paths & reload_modified_paths keep layers in sync
        w.open_editor(self.hero)
        self.ready(lambda: not w.editor.loading and len(w.editor.layers) == 1, "editor loaded hero")
        renamed = self.hero.with_name("renamed_hero.png")
        w.editor.remap_paths({self.hero: renamed})
        current = w.editor.current_layer()
        assert current is not None
        self.assertEqual(current.path, renamed)
        w.editor.remap_paths({renamed: self.hero})
        current = w.editor.current_layer()
        assert current is not None
        self.assertEqual(current.path, self.hero)

    def check_folder_lift(self, view, cards, index):
        rect = cards.visualRect(index)
        origin = view.mapFromGlobal(cards.viewport().mapToGlobal(rect.topLeft()))
        press = rect.bottomRight() - QPoint(15, 15)
        QTest.mousePress(cards.viewport(), Qt.MouseButton.LeftButton, pos=press)
        move = press - QPoint(20, 12)
        move_global = cards.viewport().mapToGlobal(move)
        event = QMouseEvent(QEvent.Type.MouseMove, QPointF(move), QPointF(move_global),
                            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(cards.viewport(), event)
        self.assertIsNotNone(view.drag)
        kind, paths, lift = view.drag
        self.assertEqual(kind, "folders")
        self.assertEqual(set(paths), {str(path) for other in view.folder_views for path in other.selected_paths()})
        origins = tuple(card.origin for card in lift.cards)
        self.assertEqual(origins[0], origin)
        self.assertEqual(len(set(origins)), len(paths))
        self.assertEqual(lift.positions, origins)
        self.ready(lambda: all(point != source for point, source in zip(lift.positions, origins)),
                   "each folder card moves away from its own position")
        local_pointer = view.mapFromGlobal(move_global)
        self.assertNotEqual(lift.positions[0], local_pointer)
        self.ready(lambda: lift.positions[0] == local_pointer and not lift.timer.isActive(),
                   "top-left corner meets the pointer")
        gathered = lift.positions
        original_members = {name: list(items) for name, items in view.settings.categories.items()}
        missed = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(local_pointer), QPointF(move_global),
                             Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(view, missed)
        self.assertIs(view.returning_lift, lift)
        self.assertEqual(lift.positions, gathered)
        lift.animation.setCurrentTime(110)
        for point, source, start in zip(lift.positions, origins, gathered):
            self.assertNotEqual(point, source)
            self.assertNotEqual(point, start)
        self.ready(lambda: view.returning_lift is None, "cancelled drag flies back")
        self.assertEqual(view.settings.categories, original_members)
        view.drag_folders(cards, index, move_global)
        lift = view.drag[2]
        self.ready(lambda: lift.positions[0] == local_pointer and not lift.timer.isActive(),
                   "card pickup after cancelled drag")
        stopped = lift.positions

        category = view.category_rows["外景采集"]
        landing = category.mapToGlobal(category.rect().center())
        move = QMouseEvent(QEvent.Type.MouseMove, QPointF(view.mapFromGlobal(landing)), QPointF(landing),
                           Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(view, move)
        target = view.mapFromGlobal(landing)
        self.assertEqual(lift.positions[0], target)
        self.assertEqual(lift.positions[1], stopped[1])
        self.assertIs(view.drag_target, category)
        release = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(view.mapFromGlobal(landing)), QPointF(landing),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(view, release)
        self.assertIsNone(view.drag)
        self.assertIs(view.returning_lift, lift)
        self.assertTrue({normalized(path) for path in paths} <= set(view.settings.categories["外景采集"]))
        self.ready(lambda: view.returning_lift is None, "classified cards also fly back")

    def choose_gallery_folder(self, anchor, folder, choose):
        completed = []

        def inspect_menu():
            menu = anchor.findChild(GalleryMenu)
            try:
                self.assertIsNotNone(menu)
                self.assertEqual(menu.actions()[0].text(), "全部图片")
                category = next(action for action in menu.actions() if action.text() == "本周精选")
                self.move_pointer(menu, menu.actionGeometry(category).center())
                sub = category.menu()
                self.ready(sub.isVisible, "hover opens the category submenu", timeout=3)
                self.assertEqual(sub.actions()[0].text(), "全部图片")
                action = next(action for action in sub.actions() if action.text() == folder.name)
                self.move_pointer(sub, sub.actionGeometry(action).center())
                leaf = action.menu()
                self.ready(leaf.isVisible, "hover opens the folder image menu", timeout=3)
                panel = leaf.findChild(ImageChoices)
                self.assertTrue(panel.cards.data_model.entries)
                self.assertEqual({entry.path.parent for entry in panel.cards.data_model.entries}, {folder})
                choose(panel.cards)
                QTest.mouseClick(panel.add, Qt.MouseButton.LeftButton)
                completed.append(bool(menu.paths))
            finally:
                if menu is not None and menu.isVisible():
                    menu.close()

        QTimer.singleShot(45, inspect_menu)
        QTest.mouseClick(anchor, Qt.MouseButton.LeftButton)
        self.assertEqual(completed, [True])

    def check_search(self):
        w, view = self.window, self.window.search_view
        first_frame = []
        def when_tool_changes(_):
            first_frame.append(self.front_cover(w.stack, SlideTransition))
        w.stack.currentChanged.connect(when_tool_changes)
        QTest.mouseClick(w.library_view.inspector.lora_box.itemAt(0).widget(), Qt.MouseButton.LeftButton)
        w.stack.currentChanged.disconnect(when_tool_changes)
        self.assertEqual(w.current_page, "search")
        self.assertTrue(first_frame and first_frame[-1])
        transition = self.find_slide(w.stack)
        self.assertIsNotNone(transition)
        self.assertEqual(transition.direction, QPoint(0, 1))
        self.assertEqual(view.lora.currentData(), "style.safetensors")
        self.ready(lambda: not view.pending, "LoRA search")
        self.assertGreaterEqual(len(view.records), 3)
        select(view.model, "studio-xl.safetensors")
        select(view.sampler, "euler")
        view.positive.setText("sunny coastline")
        view.orientation.set_value("portrait")
        view.min_width.setValue(500)
        self.ready(lambda: not view.pending, "compound search")
        self.assertEqual([Path(record["orig_path"]) for record in view.records], [self.hero])
        self.click_card(view.cards, self.hero)
        self.ready(lambda: view.inspector.generation is not None, "search inspector")
        self.shot("04_search_filters_dark")
        view.orientation.set_value("")
        self.ready(lambda: not view.pending, "expanded search")
        self.assertTrue(view.cards.focus_path(self.cave))
        self.ready(lambda: view.cards.visualRect(view.cards.currentIndex()).isValid(), "search result geometry")
        point = view.cards.visualRect(view.cards.currentIndex()).center()
        def open_library_result():
            menu = QApplication.activePopupWidget()
            if isinstance(menu, QMenu):
                menu.setActiveAction(menu.actions()[0])
                QTest.keyClick(menu, Qt.Key.Key_Return)

        timeout = QTimer(w, interval=1200, singleShot=True)
        timeout.timeout.connect(lambda: QApplication.activePopupWidget() and QApplication.activePopupWidget().close())
        timeout.start()
        QTimer.singleShot(30, open_library_result)
        view.result_menu(point)
        timeout.stop()
        self.assertEqual(w.current_page, "library")
        self.assertEqual(w.library_view.folder, self.cave.parent)
        self.assertEqual(w.library_view.photo_cards.current_entry().path, self.cave)
        w.show_page("search")
        view.cards.selectAll()
        self.assertEqual(set(view.cards.selected_paths()), {self.hero, self.cave, self.underwater})
        view.mark(flag="pick")
        self.ready(lambda: w.index.get_record(self.underwater)["flag"] == "pick", "multi-image flag")
        QTest.mouseClick(view.xy, Qt.MouseButton.LeftButton)
        self.assertEqual(w.current_page, "xy")

    def check_comfy(self):
        w, view = self.window, self.window.library_view
        w.show_page("library")
        view.set_single(True)
        self.click_card(view.film, self.hero)
        self.ready(lambda: view.inspector.generation is not None, "ComfyUI source image")
        panel = view.inspector
        with socket.socket() as unavailable:
            unavailable.bind(("127.0.0.1", 0))
            port = unavailable.getsockname()[1]
            with patch("qt_ui.inspector.ask_text", return_value=(f"127.0.0.1:{port}", True)):
                QTest.mouseClick(panel.address, Qt.MouseButton.LeftButton)
            QTest.mouseClick(panel.send_button, Qt.MouseButton.LeftButton)
            self.ready(lambda: not panel.sending, "unavailable ComfyUI")
            self.dismiss(f"未检测到本地 ComfyUI 服务 (127.0.0.1:{port})")
        requests = []

        def handle(path, body, headers):
            if path == "/system_stats":
                return 200, {"system": {}}
            if path == "/studio/load_workflow":
                requests.append(body)
                return 200, {"ok": True, "clients": 1, "name": body.get("name", "")}
            return 404, {}

        with mock_server(handle) as url:
            w.settings.comfy_url = url
            w.save_settings()
            QTest.mouseClick(panel.detect_button, Qt.MouseButton.LeftButton)
            self.ready(lambda: not panel.checking, "connection detection")
            self.assertIn("已连接", panel.connection.text())
            panel.randomize.setChecked(True)
            QTest.mouseClick(panel.send_button, Qt.MouseButton.LeftButton)
            self.ready(lambda: not panel.sending, "ComfyUI workflow open")
            self.assertIn("已将工作流加载到 ComfyUI 画布", w.notice.text())
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]["workflow"], self.workflow)
            self.assertEqual(requests[0]["name"], f"{self.hero.stem}.json")
            self.click_card(view.film, self.alternate)
            QTest.mouseClick(panel.send_button, Qt.MouseButton.LeftButton)
            self.ready(lambda: not panel.sending, "workflow-only open succeeds")
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[1]["name"], f"{self.alternate.stem}.json")
        def handle_no_bridge(path, body, headers):
            if path == "/system_stats":
                return 200, {"system": {}}
            if path == "/studio/load_workflow":
                return 405, {}
            return 404, {}

        with mock_server(handle_no_bridge) as url:
            w.settings.comfy_url = url
            w.save_settings()
            QApplication.clipboard().clear()
            QTest.mouseClick(panel.send_button, Qt.MouseButton.LeftButton)
            self.ready(lambda: not panel.sending, "clipboard fallback")
            self.assertIn("Ctrl+V", w.notice.text())
            pasted = json.loads(QApplication.clipboard().text())
            self.assertEqual(pasted["nodes"], self.workflow["nodes"])
            self.assertTrue(pasted.get("version"))
            self.assertIsInstance(pasted.get("extra"), dict)
        target = panel.export(self.base / "workflow.json")
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), self.workflow)
        w.settings.comfy_url = "http://127.0.0.1:8188"
        w.save_settings()

    def check_xy(self):
        w, xy = self.window, self.window.xy
        QTest.mouseClick(w.nav["xy"], Qt.MouseButton.LeftButton)
        self.assertTrue({normalized(self.hero), normalized(self.cave)} <= xy.pool.keys())
        self.choose_gallery_folder(xy.add_images, self.astro.parent, lambda cards: cards.selectAll())
        self.assertIn(normalized(self.astro), xy.pool)
        self.assertIn(self.astro.parent.name, {entry.subtitle for entry in xy.pool_cards.data_model.entries})
        self.assertEqual(w.nav["xy"].text(), "对比")
        self.assertEqual(w.search_view.xy.text(), "加入对比池")
        actions = w.library_view.photo_menu.actions()
        self.assertFalse(any(action.isSeparator() for action in actions))
        self.assertNotIn("双图对比…", [action.text() for action in actions])
        self.assertEqual(actions[0].text(), "加入对比池")

        def ctrl_click(path):
            cards = xy.pool_cards
            index = next(cards.data_model.index(i) for i, entry in enumerate(cards.data_model.entries) if entry.path == path)
            cards.scrollTo(index)
            QTest.mouseClick(cards.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
                             pos=cards.visualRect(index).center())

        before = xy.spec().cells
        self.assertFalse(xy.compare_button.isEnabled())
        ctrl_click(self.cave)
        ctrl_click(self.hero)
        self.assertEqual(xy.compare_selection, [self.cave, self.hero])
        self.assertEqual(xy.pool_cards.order_badges, {normalized(self.cave): "1", normalized(self.hero): "2"})
        ctrl_click(self.astro)
        self.assertEqual(xy.compare_selection, [self.hero, self.astro])
        self.assertEqual(xy.pool_cards.order_badges, {normalized(self.hero): "1", normalized(self.astro): "2"})
        self.assertEqual(set(xy.pool_cards.selected_paths()), {self.hero, self.astro})
        self.assertEqual(xy.cells, before)
        with patch("qt_ui.xy_studio.compare_images") as compare:
            QTest.mouseClick(xy.compare_button, Qt.MouseButton.LeftButton)
            compare.assert_called_once_with(xy, w, [self.hero, self.astro])
        xy.pool_cards.clearSelection()
        QTest.mouseClick(xy.rows.lineEdit(), Qt.MouseButton.LeftButton)
        xy.rows.lineEdit().selectAll()
        QTest.keyClicks(xy.rows.lineEdit(), "4")
        self.assertEqual(xy.rows.lineEdit().text(), "4")
        QTest.mouseClick(xy.slots[1, 0], Qt.MouseButton.LeftButton, pos=QPoint(22, 25))
        self.ready(lambda: len(xy.cells) == 4 and (3, 0) in xy.slots, "typed rows then clicked a matrix slot")
        xy.rows.setValue(3)
        xy.cols.setValue(4)
        xy.rows.setValue(2)
        xy.cols.setValue(3)
        self.ready(lambda: len(xy.cells) == 2 and len(xy.cells[0]) == 3, "matrix dimensions")
        xy.title.setText("海岸与夜空 · 曝光对比")
        xy.x_name.setText("LoRA 权重")
        xy.y_name.setText("场景")
        for item, value in zip(xy.x_fields, ("0.65", "0.80", "1.00")):
            item.setText(value)
        for item, value in zip(xy.y_fields, ("海岸样片", "夜空实验")):
            item.setText(value)
        QTest.mouseClick(xy.slots[0, 0], Qt.MouseButton.LeftButton, pos=QPoint(22, 25))
        self.click_card(xy.pool_cards, self.hero)
        self.assertEqual(xy.cells[0][0], self.hero)
        self.assertEqual(xy.active_slot, (0, 1))
        self.click_card(xy.pool_cards, self.cave)
        self.assertEqual(xy.active_slot, (0, 2))
        self.drop(xy.slots[0, 1], "slot", [0, 0])
        self.assertEqual(xy.cells[0][:2], [self.cave, self.hero])
        self.drop(xy.slots[0, 2], "images", [str(self.underwater)])
        self.drop(xy.slots[1, 0], "images", [str(self.astro)])
        self.drop(xy.slots[1, 1], "images", [str(self.blue)])
        self.drop(xy.slots[1, 2], "images", [str(self.hero)])
        self.assertEqual(xy.positions()[normalized(self.hero)], ["R1·C2", "R2·C3"])
        self.assertEqual(next(item.badges for item in xy.pool_cards.data_model.entries if item.path == self.hero),
                         ("R1·C2", "R2·C3"))
        xy.transpose()
        self.assertEqual((xy.rows.value(), xy.cols.value()), (3, 2))
        self.assertEqual(xy.x_name.text(), "场景")
        self.assertEqual(xy.cells[1][0], self.hero)
        xy.transpose()
        xy.activate(1, 2)
        self.ready(lambda: xy.preview_ready, "XY preview")
        self.assertLessEqual(max(xy.preview.pixmap.width(), xy.preview.pixmap.height()), 720)
        self.shot("05_xy_studio_dark")
        result = self.base / "comparison.png"
        xy.export(result)
        self.ready(lambda: not xy.exporting, "XY PNG export")
        with Image.open(result) as image:
            self.assertEqual(image.format, "PNG")
            self.assertGreater(image.width, 1500)

    def check_tagger_viewer(self, tagger):
        first, *_, last = tagger.filtered
        source = first.read_bytes()
        self.assertTrue(tagger.cards.focus_path(first))
        previous, following = tagger.preview.navigation
        self.assertFalse(previous.isVisible())
        self.assertTrue(following.isVisible())
        QTest.mouseClick(tagger.enlarge, Qt.MouseButton.LeftButton)
        viewer = tagger.image_viewer
        self.assertIsNotNone(viewer)
        preview = viewer.preview
        self.ready(lambda: not preview.pixmap.isNull(), "large tagger image")
        pen = next(item for item in viewer.findChildren(QPushButton) if item.text() == "临时画笔")
        QTest.mouseClick(pen, Qt.MouseButton.LeftButton)
        self.assertTrue(preview.drawing)
        center = preview.image_box().center().toPoint()
        preview.ink = QColor("#06ff78")
        QTest.mousePress(preview, Qt.MouseButton.LeftButton, pos=center)
        self.move_pointer(preview, center + QPoint(32, 0), buttons=Qt.MouseButton.LeftButton)
        capture = preview.grab().toImage()
        dpr = capture.devicePixelRatio() or 1.0
        target = center + QPoint(12, 0)
        cx, cy = round(target.x() * dpr), round(target.y() * dpr)
        neighborhood = {
            capture.pixelColor(x, y).name()
            for dx in (-1, 0, 1) for dy in (-1, 0, 1)
            if 0 <= (x := cx + dx) < capture.width() and 0 <= (y := cy + dy) < capture.height()
        }
        self.assertIn("#06ff78", neighborhood)
        QTest.mouseRelease(preview, Qt.MouseButton.LeftButton, pos=center + QPoint(32, 0))
        self.assertEqual(len(preview.marks[first]), 1)
        self.assertFalse(viewer.previous.isVisible())
        while viewer.index + 1 < len(viewer.paths):
            QTest.mouseClick(viewer.next, Qt.MouseButton.LeftButton)
            self.assertEqual(tagger.path, viewer.preview.path)
            self.assertEqual(tagger.cards.current_entry().path, viewer.preview.path)
        self.assertEqual(tagger.path, last)
        self.assertFalse(viewer.next.isVisible())
        self.assertFalse(following.isVisible())
        QTest.keyClick(viewer, Qt.Key.Key_Escape)
        self.assertIsNone(tagger.image_viewer)
        self.assertTrue(tagger.cards.focus_path(first))
        tagger.open_image_viewer()
        self.assertFalse(tagger.image_viewer.preview.marks)
        tagger.image_viewer.close()
        self.assertEqual(first.read_bytes(), source)

    def check_model_download_controls(self, tagger):
        folder = self.base / "临时模型目录"

        def download_trial(targets, config, progress, cancelled, *, download):
            download.report(DownloadProgress("start", folder))
            download.report(DownloadProgress("transfer", folder, "model.onnx", 512 * 1024, 1048576))
            if not download.pause_requested.wait(5):
                raise AssertionError("Pause was not received")
            download.report(DownloadProgress("paused", folder, "model.onnx"))
            if not cancelled.wait(10):
                raise AssertionError("Discard was not received")
            download.report(DownloadProgress("discarded", folder))
            download.report(DownloadProgress("end", folder))
            return BatchResult(len(targets), cancelled=True)

        with patch("tagger_engine.batch_interrogate", side_effect=download_trial):
            tagger.run_batch(True)
            self.ready(lambda: tagger.pause_download.isVisible() and "50.0%" in tagger.log.toPlainText(), "download log")
            self.assertIn(str(folder), tagger.log.toPlainText())
            self.assertIn("默认目录", tagger.log.toPlainText())
            QTest.mouseClick(tagger.pause_download, Qt.MouseButton.LeftButton)
            self.ready(lambda: tagger.progress_text.text() == "已暂停下载", "paused download")
            self.assertEqual(tagger.pause_download.text(), "继续下载")
            QTest.mouseClick(tagger.pause_download, Qt.MouseButton.LeftButton)
            self.assertFalse(tagger.model_download.pause_requested.is_set())
            QTest.mouseClick(tagger.discard_download, Qt.MouseButton.LeftButton)
            self.ready(lambda: not tagger.busy, "stopped download")
            self.assertIn("已删除未完成的下载", tagger.log.toPlainText())
            self.assertFalse(tagger.download_controls.isVisible())
            tagger.log_panel.toggle.setChecked(False)

    def check_tagger(self):
        w, tagger = self.window, self.window.tagger
        w.open_tagger(self.hero)
        self.ready(lambda: not tagger.loading and tagger.path == self.hero, "dataset and TXT")
        self.check_tagger_viewer(tagger)
        self.check_model_download_controls(tagger)
        tags = tagger.filter_tag_buttons
        QTest.mouseClick(tags[0][1], Qt.MouseButton.LeftButton)
        QTest.mouseClick(tags[2][1], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(tagger.contains.text(), ", ".join(tag for tag, _ in tags[:3]))
        self.assertTrue(all(item.property("filterSelected") for _, item in tags[:3]))
        QTest.mouseClick(tags[1][1], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(tagger.contains.text(), tags[1][0])
        tagger.contains.clear()
        frequencies = tagger.frequencies
        tagger.counts.update({f"word_{i}": 99 - i for i in range(60)})
        tagger.refresh_stats()
        self.ready(lambda: frequencies.visualItemRect(frequencies.item(10)).isValid(), "frequency chip layout")
        first = frequencies.visualItemRect(frequencies.item(0))
        second = frequencies.visualItemRect(frequencies.item(1))
        self.assertEqual(first.top(), second.top())
        self.assertGreater(second.left(), first.right())
        self.assertTrue(any(frequencies.visualItemRect(frequencies.item(index)).top() > first.top()
                            for index in range(2, 15)))
        for index, modifiers in ((0, Qt.KeyboardModifier.NoModifier), (2, Qt.KeyboardModifier.ShiftModifier)):
            QTest.mouseClick(frequencies.viewport(), Qt.MouseButton.LeftButton, modifiers,
                             pos=frequencies.visualItemRect(frequencies.item(index)).center())
        self.assertEqual(tagger.contains.text(), ", ".join(tagger.frequency_tags[:3]))
        self.assertEqual(len(frequencies.selectedItems()), 3)
        tagger.refresh_counts()
        tagger.freq_search.setText("ocean")
        item = frequencies.item(0)
        self.assertEqual(item.text(), f"ocean - {tagger.counts['ocean']}")
        self.ready(lambda: frequencies.visualItemRect(item).isValid(), "searchable frequency chip")
        QTest.mouseClick(frequencies.viewport(), Qt.MouseButton.LeftButton, pos=frequencies.visualItemRect(item).center())
        self.assertEqual(tagger.contains.text(), "ocean")
        tagger.freq_search.clear()
        self.assertEqual([tagger.wd_model.itemData(i) for i in range(tagger.wd_model.count())],
                         ["wd-eva02-large-tagger-v3", "wd-swinv2-tagger-v3", "wd-vit-tagger-v3",
                          PIXAI_V1, ANIMETIMM_EVA02])
        for model_id in (PIXAI_V1, ANIMETIMM_EVA02):
            select(tagger.wd_model, model_id)
            self.assertEqual(tagger.config().model_id, model_id)
            self.assertTrue(tagger.controls["use_model_thresholds"].isVisible())
            self.assertTrue(tagger.manual_thresholds.isHidden())
            self.assertEqual(tagger.model_access.isVisible(), model_id == ANIMETIMM_EVA02)
        tagger.controls["use_model_thresholds"].setChecked(False)
        self.assertTrue(tagger.manual_thresholds.isVisible())
        tagger.controls["use_model_thresholds"].setChecked(True)
        select(tagger.wd_model, "wd-eva02-large-tagger-v3")
        tagger.contains.setText("ocean, sandstone")
        self.ready(lambda: tagger.filtered == [self.hero], "AND tag filter")
        tagger.combine.set_value("or")
        self.ready(lambda: len(tagger.filtered) == 3, "OR tag filter")
        tagger.exclude.setText("overcast")
        self.ready(lambda: self.cave not in tagger.filtered, "negative tag filter")
        tagger.contains.clear()
        tagger.exclude.clear()
        tagger.new_tag.setText("curated")
        QTest.keyClick(tagger.new_tag, Qt.Key.Key_Return)
        self.assertIn("curated", tagger.raw.toPlainText())
        self.assertTrue(tagger.save_all.isEnabled())
        tagger.edit_mode.set_value("raw")
        QTest.keyClick(tagger.raw, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        self.ready(lambda: not tagger.busy and "curated" in self.hero.with_suffix(".txt").read_text(encoding="utf-8"),
                   "manual save from Ctrl+S")
        tagger.edit_mode.set_value("chips")
        self.assertEqual(tagger.counts["curated"], 1)
        tagger.controls["prefix_tags"].setText("coast_trigger, curated")
        tagger.controls["threshold"].setValue(.50)
        tagger.controls["character_threshold"].setValue(.80)
        tagger.controls["exclude_tags"].setText("unwanted")
        tagger.controls["additional_tags"].setText("shoreline")
        tagger.controls["create_backup"].setChecked(True)
        select(tagger.controls["conflict_mode"], "overwrite")
        original = self.hero.with_suffix(".txt").read_bytes()
        predictions = {"general": [("coastline_view", .92), ("unwanted", .96), ("below_threshold", .45)],
                       "character": [("low_char", .79), ("high_char", .91)], "rating": [("safe", .99)]}
        with patch("tagger_engine.WD14Tagger.interrogate", return_value=predictions) as annotate:
            QTest.mouseClick(tagger.trial, Qt.MouseButton.LeftButton)
            self.ready(lambda: not tagger.busy and tagger.trial_caption is not None, "dry trial")
            self.assertEqual(self.hero.with_suffix(".txt").read_bytes(), original)
            for dialog in tagger.findChildren(QDialog):
                if dialog.isVisible():
                    dialog.accept()
            tagger.contains.setText("curated")
            self.ready(lambda: tagger.filtered == [self.hero], "WD14 batch target filter")
            select(tagger.scope, "filtered")
            QTest.mouseClick(tagger.run_button, Qt.MouseButton.LeftButton)
            self.ready(lambda: not tagger.busy and not tagger.loading and tagger.last_result is not None,
                       "mock WD14 batch")
            self.assertEqual(annotate.call_count, 2)
        result = tagger.last_result
        self.assertEqual((result.processed, result.failed), (1, 0))
        produced = self.hero.with_suffix(".txt").read_text(encoding="utf-8")
        self.assertEqual(produced, "coast_trigger, curated, shoreline, coastline view, high char")
        self.assertEqual(result.results[0].backup_path.read_bytes(), original)
        self.assertIn(".caption_backups", result.results[0].backup_path.parts)
        tagger.contains.clear()
        self.ready(lambda: not w.indexing and len(tagger.filtered) == 5, "updated captions and refreshed index")
        self.click_card(tagger.cards, self.hero)
        self.shot("06_tagger_wd14_dark")
        llm_requests = []

        def llm(path, body, headers):
            llm_requests.append((path, body, headers.get("Authorization")))
            if path == "/v1/models":
                return 200, {"data": [{"id": "vision-fixture", "supported_reasoning_efforts": ["low", "high"]},
                                     {"id": "vision-no-effort"}]}
            return 200, {"choices": [{"message": {"content": "A bright coast beneath a blue sky, with sandstone reflected in still water."}}]}

        tagger.engine.set_value("llm")
        select(tagger.provider, "llm-openai")
        select(tagger.controls["template_preset"], "natural-caption")
        self.assertFalse(tagger.refresh_models.isEnabled())
        self.assertFalse(tagger.reasoning_effort.isEnabled())
        tagger.controls["api_key"].setText("mock-key")
        tagger.controls["prefix_tags"].clear()
        tagger.controls["user_template"].setPlainText("{filename}\n先前标签：{existing_caption}")
        tagger.controls["additional_tags"].clear()
        select(tagger.scope, "current")
        with mock_server(llm) as url:
            tagger.controls["api_base"].setText(url + "/v1")
            self.assertTrue(tagger.refresh_models.isEnabled())
            QTest.mouseClick(tagger.refresh_models, Qt.MouseButton.LeftButton)
            self.ready(lambda: tagger.llm_model.count() == 2, "model list discovery")
            tagger.llm_model.setCurrentIndex(1)
            self.assertFalse(tagger.reasoning_effort.isEnabled())
            tagger.llm_model.setCurrentIndex(0)
            self.assertTrue(tagger.reasoning_effort.isEnabled())
            self.assertEqual([tagger.reasoning_effort.itemData(i) for i in range(tagger.reasoning_effort.count())],
                             ["", "low", "high"])
            select(tagger.reasoning_effort, "high")
            QTest.mouseClick(tagger.run_button, Qt.MouseButton.LeftButton)
            self.ready(lambda: not tagger.busy and not tagger.loading and tagger.last_result is not None,
                       "OpenAI-compatible server")
        self.assertEqual(tagger.last_result.processed, 1)
        sentence = self.hero.with_suffix(".txt").read_text(encoding="utf-8")
        self.assertTrue(sentence.startswith("A bright coast beneath"))
        self.assertEqual(llm_requests[0], ("/v1/models", None, "Bearer mock-key"))
        path, payload, key = llm_requests[1]
        self.assertEqual((path, key, payload["model"]), ("/v1/chat/completions", "Bearer mock-key", "vision-fixture"))
        self.assertEqual(payload["reasoning_effort"], "high")
        content = payload["messages"][1]["content"]
        self.assertIn(self.hero.name, content[0]["text"])
        self.assertIn("coast_trigger", content[0]["text"])
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.ready(lambda: self.hero in tagger.filtered, "clear tag filter")
        self.click_card(tagger.cards, self.hero)
        tagger.edit_mode.set_value("raw")
        self.assertEqual(tagger.raw.toPlainText(), sentence)
        self.shot("07_tagger_llm_dark")

    def check_editor(self):
        w, view = self.window, self.window.editor
        w.open_editor(self.hero)
        self.ready(lambda: bool(view.canvas.pixmaps) and not view.loading, "loaded editor layer")
        self.assertEqual(view.current_layer().source.size, (660, 890))
        QTest.mouseClick(view.tool_buttons["crop"], Qt.MouseButton.LeftButton)
        select(view.ratio, "1:1")
        self.assertEqual(round(view.crop_box.width()), round(view.crop_box.height()))
        self.shot("08_editor_dark")
        QTest.mouseClick(view.apply_crop_button, Qt.MouseButton.LeftButton)
        self.assertEqual((view.current_layer().width, view.current_layer().height), (660, 660))
        QTest.mouseClick(view.undo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(view.current_layer().height, 890)
        QTest.mouseClick(view.redo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(view.current_layer().height, 660)
        for shape in ("圆形", "椭圆", "三角形"):
            select(view.crop_shape, shape)
            QTest.mouseClick(view.apply_crop_button, Qt.MouseButton.LeftButton)
            alpha = layer_image(view.current_layer()).getchannel("A")
            self.assertEqual(alpha.getpixel((0, 0)), 0)
            self.assertEqual(alpha.getpixel((alpha.width // 2, alpha.height // 2)), 255)
            view.undo()
        select(view.crop_shape, "矩形")
        view.keep_metadata.setChecked(True)
        view.copy_caption.setChecked(True)
        export = self.base / "editor-output.png"
        view.export(export)
        self.ready(lambda: not view.exporting, "edited PNG export")
        self.assertEqual(load_generation(export).size, (660, 660))
        self.assertEqual(json.loads(load_generation(export).raw["prompt"]), self.api)
        self.assertEqual(export.with_suffix(".txt").read_bytes(), self.hero.with_suffix(".txt").read_bytes())
        layer = view.current_layer()
        self.ready(lambda: len(view.canvas.pixmaps) == 1 and
                   view.canvas.pixmaps[0].pixmap().height() == 660, "cropped canvas repaint")
        center = view.canvas.mapFromScene(QPointF(layer.x + 200, layer.y + 200))
        for tool, mark in (("brush", Stroke), ("mosaic", Mosaic), ("text", TextMark)):
            QTest.mouseClick(view.tool_buttons[tool], Qt.MouseButton.LeftButton)
            if tool == "text":
                view.text_mark.setPlainText("光线")
            if tool == "text":
                QTest.mouseClick(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center)
            else:
                self.ready(lambda: view.canvas.displayed_layers[0] is view.current_layer(), "committed stroke raster")
                before = view.canvas.pixmaps[0].pixmap().cacheKey()
                QTest.mousePress(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center)
                self.move_pointer(view.canvas.viewport(), center + QPoint(28, 14), buttons=Qt.MouseButton.LeftButton)
                self.ready(lambda: view.canvas.pixmaps[0].pixmap().cacheKey() != before, f"live {tool} feedback")
                self.assertIsNotNone(view.live_stroke)
                QTest.mouseRelease(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center + QPoint(28, 14))
            self.assertIsInstance(view.current_layer().strokes[-1], mark)
        self.check_text_boxes(view)
        layer = view.current_layer()
        center = view.canvas.mapFromScene(QPointF(layer.x + 200, layer.y + 200))
        with patch("qt_ui.editor_view.person_mask", return_value=Image.new("L", (32, 32), 255)):
            QTest.mouseClick(view.tool_buttons["person"], Qt.MouseButton.LeftButton)
            self.ready(lambda: not view.detecting and view.current_layer().subject is not None, "person mask applied")
        QTest.mouseClick(view.tool_buttons["erase"], Qt.MouseButton.LeftButton)
        self.ready(lambda: view.canvas.displayed_layers[0] is view.current_layer(), "mask raster")
        QTest.mousePress(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center)
        self.ready(lambda: view.canvas.pixmaps[0].pixmap().toImage().pixelColor(200, 200).alpha() == 0, "live erase alpha")
        QTest.mouseRelease(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center)
        self.assertEqual(view.current_layer().subject.strokes[-1].opacity, 0)
        self.assertEqual(layer_image(view.current_layer()).getchannel("A").getextrema(), (0, 255))
        QTest.mouseClick(view.tool_buttons["keep"], Qt.MouseButton.LeftButton)
        self.ready(lambda: view.canvas.displayed_layers[0] is view.current_layer(), "erased raster")
        QTest.mousePress(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center)
        self.ready(lambda: view.canvas.pixmaps[0].pixmap().toImage().pixelColor(200, 200).alpha() == 255, "live restore alpha")
        QTest.mouseRelease(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center)
        self.assertEqual(view.current_layer().subject.strokes[-1].opacity, 255)
        QTest.mouseClick(view.tool_buttons["rubber"], Qt.MouseButton.LeftButton)
        self.ready(lambda: view.canvas.displayed_layers[0] is view.current_layer(), "restored raster")
        layer = view.current_layer()
        base = layer.source.getpixel((layer.crop[0] + 200, layer.crop[1] + 200))
        painted = layer_image(layer).getpixel((200, 200))
        self.assertNotEqual(painted, base)
        QTest.mousePress(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center)
        self.ready(lambda: view.canvas.pixmaps[0].pixmap().toImage().pixelColor(200, 200).getRgb() == base, "live eraser")
        QTest.mouseRelease(view.canvas.viewport(), Qt.MouseButton.LeftButton, pos=center)
        self.assertIsInstance(view.current_layer().strokes[-1], Eraser)
        self.assertEqual(view.current_layer().subject.strokes[-1].opacity, 255)
        self.assertEqual(layer_image(view.current_layer()).getpixel((200, 200)), base)
        view.undo()
        self.assertEqual(layer_image(view.current_layer()).getpixel((200, 200)), painted)
        self.check_editor_camera(view)
        self.choose_gallery_folder(view.load_button, self.cave.parent, lambda cards: self.click_card(cards, self.cave))
        self.ready(lambda: len(view.layers) == 2 and not view.loading, "layer added from library")
        view.set_mode("move")
        view.grid_visible.setChecked(True)
        view.grid_snap.setChecked(True)
        self.assertEqual(view.snapped(QPointF(30, 38)), QPointF(32, 32))
        view.grid_gap.setValue(24)
        QTest.mouseClick(view.arrange_button, Qt.MouseButton.LeftButton)
        self.assertEqual(view.layers[1].x, view.layers[0].width + 24)

    def check_text_boxes(self, view):
        controller = view.canvas.text_boxes
        canvas = view.canvas.viewport()

        def handles():
            return controller.screen_handles(view.current_layer(), controller.selected())

        def drag(start, end, modifier=Qt.KeyboardModifier.NoModifier):
            QTest.mousePress(canvas, Qt.MouseButton.LeftButton, modifier, start)
            self.move_pointer(canvas, end, buttons=Qt.MouseButton.LeftButton, modifiers=modifier)
            self.assertIsNotNone(controller.drag)
            QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, modifier, end)

        original = controller.selected()
        points, _ = handles()
        corner = points[(1, 1)].toPoint()
        drag(corner, corner + QPoint(95, 67))
        enlarged = controller.selected()
        self.assertEqual(len(enlarged.box), 2)
        self.assertGreater(enlarged.box[0], original.size * 2)
        points, project = handles()
        for key, cursor in (((-1, -1), Qt.CursorShape.SizeFDiagCursor), ((1, -1), Qt.CursorShape.SizeBDiagCursor),
                            ((0, -1), Qt.CursorShape.SizeVerCursor), ((1, 0), Qt.CursorShape.SizeHorCursor),
                            ("rotate", Qt.CursorShape.BitmapCursor)):
            self.move_pointer(canvas, points[key].toPoint())
            self.assertEqual(canvas.cursor().shape(), cursor)
        body = project.map(QPointF(enlarged.box[0] * .65, enlarged.box[1] * .7)).toPoint()
        self.move_pointer(canvas, body)
        self.assertEqual(canvas.cursor().shape(), Qt.CursorShape.SizeAllCursor)
        drag(body, body + QPoint(32, 24))
        self.assertNotEqual(controller.selected().point, enlarged.point)
        points, project = handles()
        mark = controller.selected()
        mid = project.map(QPointF(mark.box[0] / 2, mark.box[1] / 2))
        radius = (points["rotate"] - mid).manhattanLength()
        drag(points["rotate"].toPoint(), (mid + QPointF(radius, 0)).toPoint(), Qt.KeyboardModifier.ShiftModifier)
        self.assertAlmostEqual(controller.selected().angle, 90, delta=.1)
        select(view.text_align, "right")
        self.assertEqual(controller.selected().align, "right")
        from typefaces import text_ink_box
        _, project = handles()
        l, t, r, b = text_ink_box(controller.selected())
        text_point = project.map(QPointF((l + r) / 2, (t + b) / 2)).toPoint()
        self.move_pointer(canvas, text_point)
        self.assertEqual(canvas.cursor().shape(), Qt.CursorShape.IBeamCursor)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=text_point)
        self.assertTrue(controller.editing)
        QTest.keyClick(view.canvas, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(view.canvas, "New text")
        QTest.keyClick(view.canvas, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.assertFalse(controller.editing)
        self.assertEqual(controller.selected().text, "New text")

    def check_editor_camera(self, view):
        view.set_mode("move")
        canvas = view.canvas
        layer = view.current_layer()
        before = canvas.mapFromScene(QPointF(layer.x + 300, layer.y + 320))
        shifted = before + QPoint(48, 26)
        QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=before)
        self.move_pointer(canvas.viewport(), shifted, buttons=Qt.MouseButton.LeftButton)
        QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=shifted)
        layer = view.current_layer()
        actual = canvas.mapFromScene(QPointF(layer.x + 300, layer.y + 320))
        self.assertLessEqual((actual - shifted).manhattanLength(), 3)
        for point, delta in ((QPoint(83, 110), 120), (QPoint(230, 176), -360)):
            anchor = canvas.mapToScene(point)
            factor = canvas.transform().m11()
            wheel = QWheelEvent(QPointF(point), QPointF(canvas.viewport().mapToGlobal(point)), QPoint(),
                                QPoint(0, delta), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.ScrollUpdate, False)
            QApplication.sendEvent(canvas.viewport(), wheel)
            self.assertNotEqual(canvas.transform().m11(), factor)
            self.assertLessEqual((canvas.mapFromScene(anchor) - point).manhattanLength(), 3)

    def check_persistence(self):
        w = self.window
        w.tagger.persist()
        persisted = Settings()
        self.assertEqual(persisted.theme, "dark")
        self.assertEqual(persisted.tagger_config["model_id"], "llm-openai")
        self.assertEqual(persisted.last_xy_spec["x_axis_name"], "LoRA 权重")
        self.assertEqual(len(persisted.last_xy_spec["pool"]), 5)
        w.scan_library(force=True)
        self.ready(lambda: w.index_stats is not None and not w.scan_active and not w.indexing, "forced index rebuild")
        self.assertGreaterEqual(w.index_stats["updated"], 20)
        self.assertEqual(w.index.get_record(self.hero)["flag"], "pick")
        self.assertNotIn("rating", w.index.get_record(self.hero))

    def check_trash(self):
        w, search = self.window, self.window.search_view
        w.show_page("search")
        search.clear_filters()
        w.annotate([self.cave], flag="reject")
        self.ready(lambda: w.index.get_record(self.cave)["flag"] == "reject", "rejected fixture")
        select(search.flag, "reject")
        self.ready(lambda: not search.pending and search.trash.isEnabled(), "reject-only cleanup")
        self.assertEqual([Path(record["orig_path"]) for record in search.records], [self.cave])
        moved = []

        def move(path):
            source = Path(path)
            source.rename(self.base / source.name)
            moved.append(source)
            return True

        with (patch("qt_ui.search_view.confirm", return_value=True),
              patch("qt_ui.library_view.confirm", return_value=True),
              patch.object(QFile, "moveToTrash", side_effect=move)):
            QTest.mouseClick(search.trash, Qt.MouseButton.LeftButton)
            self.ready(lambda: w.index.get_record(self.cave) is None, "recycled image removed from index")
            self.assertTrue(self.cave.with_suffix(".txt").is_file())
            folder = self.root / "花房记录"
            w.library_view.recycle_folder(folder)
            self.ready(lambda: not w.scan_active and not w.indexing and
                       all(item.path != folder for item in w.folders), "recycled folder removed from library")
        self.assertEqual(moved, [self.cave, folder])


    def test_v416_search_tags_category_drag_and_editor_layers(self):
        w = self.window
        root = self.root
        w.settings.categories = {
            "外景采集": [str(root / "海岸光线")],
            "本周精选": [str(root / "深空实验")],
        }
        w.settings.skin = "studio"
        w.settings.theme = "dark"
        w.apply_theme()
        w.library_view.on_library()
        QTest.qWait(60)

        # 1. Folder search supports image tags (caption/prompt) in addition to filename
        w.library_view.open_folder(root / "海岸光线")
        self.ready(lambda: len(w.library_view.records) >= 3, "folder records loaded")
        w.library_view.set_search("sandstone")
        matched = [entry.path.name for entry in w.library_view.photo_cards.data_model.entries]
        self.assertIn(self.hero.name, matched)
        self.assertNotIn(self.cave.name, matched)
        w.library_view.set_search("swimmer sun")
        matched_multi = [entry.path.name for entry in w.library_view.photo_cards.data_model.entries]
        self.assertEqual(matched_multi, [self.underwater.name])
        w.library_view.set_search("")
        w.library_view.go_home()

        # 2. Dark-mode category drag ghost has dark themed background, never white (#f0f0f0)
        row_widget = w.library_view.category_rows["外景采集"]
        start = row_widget.item.rect().center()
        QTest.mousePress(row_widget.item, Qt.MouseButton.LeftButton, pos=start)
        moved = start + QPoint(0, 16)
        g_moved = row_widget.item.mapToGlobal(moved)
        QApplication.sendEvent(
            row_widget.item,
            QMouseEvent(QEvent.Type.MouseMove, QPointF(moved), QPointF(g_moved),
                        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier),
        )
        self.assertIsNotNone(w.library_view.drag)
        kind, _, lift = w.library_view.drag
        self.assertEqual(kind, "category")
        ghost_img = lift.cards[0].image.toImage()
        sample = ghost_img.pixelColor(ghost_img.width() // 2, 2)
        self.assertLess(sample.red(), 120)
        self.assertLess(sample.green(), 120)
        self.assertLess(sample.blue(), 140)
        QApplication.sendEvent(
            w.library_view,
            QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(10, 10), QPointF(g_moved),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier),
        )
        self.ready(lambda: w.library_view.returning_lift is None, "category drag cleaned up")

        # 3. Editor: top duplicate "添加图层" button removed; right-side "+" retained
        w.show_page("editor")
        ed = w.editor
        self.assertNotIn(ed.load_button, ed.toolbar.findChildren(type(ed.load_button)))

        # 4. Smart auto-layout: 2 images side-by-side, 3 images 2-top + 1-bottom-left
        p1, p2, p3 = self.hero, self.cave, self.astro
        ed.load_paths([p1, p2], append=False)
        self.ready(lambda: not ed.loading and len(ed.layers) == 2, "loaded 2 layers")
        self.assertEqual(ed.layers[0].x, 0)
        self.assertEqual(ed.layers[0].y, 0)
        self.assertGreater(ed.layers[1].x, ed.layers[0].width)
        self.assertEqual(ed.layers[1].y, 0)

        ed.load_paths([p1, p2, p3], append=False)
        self.ready(lambda: not ed.loading and len(ed.layers) == 3, "loaded 3 layers")
        self.assertEqual((ed.layers[0].x, ed.layers[0].y), (0, 0))
        self.assertGreater(ed.layers[1].x, 0)
        self.assertEqual(ed.layers[1].y, 0)
        self.assertEqual(ed.layers[2].x, 0)
        self.assertGreater(ed.layers[2].y, 0)

        # 5. Layer list drag-to-reorder changes Z-order
        paths_before = [layer.path for layer in ed.layers]
        ed.reorder_layer(0, 0)
        self.assertEqual(ed.layers[-1].path, paths_before[0])

        # 6. Drag layer to canvas drops its top-left corner at pointer and prevents duplicates
        ed.load_paths([p1], append=True)
        self.ready(lambda: not ed.loading and len(ed.layers) == 4, "added duplicate for test")
        p1_index = next(i for i, layer in enumerate(ed.layers) if layer.path == p1)
        ed.grid_snap.setChecked(False)
        ed.place_layer_at(p1_index, QPointF(320, 240))
        p1_layers = [layer for layer in ed.layers if layer.path == p1]
        self.assertEqual(len(p1_layers), 1)
        self.assertEqual((p1_layers[0].x, p1_layers[0].y), (320, 240))


if __name__ == "__main__":
    unittest.main(verbosity=2)
