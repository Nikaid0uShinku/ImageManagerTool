"""Cascading gallery menus with an inline image browser."""

from collections import Counter

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QMenu, QWidget, QWidgetAction

from library import normalized

from .theme import tag_widget
from .widgets import Cards, Entry, SearchField, button, label, layout, row


class ImageChoices(QWidget):
    def __init__(self, menu, loader, folders, multiple, size, choose, index=None):
        super().__init__(menu)
        self.setFixedSize(*size)
        self.folders = folders
        self.index = index
        self._records = None
        box = layout(self, margin=9, spacing=7)
        self.search = SearchField("搜索文件名或 Tag / Prompt")
        self.search.recolor()
        box.addWidget(self.search)
        self.cards = Cards(loader, width=121, multi=multiple, fill_width=True)
        box.addWidget(self.cards, 1)
        self.empty = label("没有符合条件的图库图片", "muted")
        box.addWidget(self.empty)
        self.count = label("", "muted")
        self.add = button("添加所选图片" if multiple else "使用所选图片",
                          lambda: choose(self.cards.selected_paths()), role="primary")
        box.addLayout(row(self.count, None, self.add))
        self.cards.activated.connect(lambda _: choose(self.cards.selected_paths()))
        self.cards.selectionModel().selectionChanged.connect(self.selection_changed)
        self.search.textChanged.connect(self.refresh)
        self.refresh()

    def _ensure_records(self):
        if self._records is None:
            self._records = {}
            if self.index is not None and self.folders:
                try:
                    rows = self.index.query({"folder_keys": [folder.path for folder, _ in self.folders]})
                    self._records = {row["path"]: row for row in rows}
                except Exception:
                    self._records = {}
        return self._records

    @staticmethod
    def _matches(photo, record, terms):
        if not terms:
            return True
        parts = [photo.path.name]
        if record:
            for field in ("caption_text", "positive", "negative", "model", "sampler"):
                value = record.get(field)
                if value:
                    parts.append(str(value))
            loras = record.get("loras")
            if loras:
                parts.extend(str(item.get("name") or "") for item in loras if isinstance(item, dict))
        haystack = " ".join(parts).casefold()
        return all(term in haystack for term in terms)

    def refresh(self):
        raw = self.search.text().strip().casefold()
        terms = [part for part in raw.replace("，", ",").replace(",", " ").split() if part]
        records = self._ensure_records() if terms else {}
        entries = (Entry(photo.path, photo.path.name, folder.path.name, stamp=photo.modified, kind=photo.kind)
                   for folder, photos in self.folders for photo in photos
                   if self._matches(photo, records.get(normalized(photo.path)), terms))
        self.cards.set_entries(entries, preserve=True)
        self.empty.setVisible(self.cards.data_model.rowCount() == 0)
        self.selection_changed()

    def selection_changed(self):
        count = len(self.cards.selectedIndexes())
        self.count.setText(f"已选 {count} 张" if count else "")
        self.add.setEnabled(count > 0)


class GalleryMenu(QMenu):
    def __init__(self, anchor, studio, *, multiple=True):
        super().__init__(anchor)
        self.studio = studio
        self.multiple = multiple
        self.paths = []
        tag_widget(self, studio)
        screen = anchor.screen().availableGeometry()
        self.browser_size = (min(490, max(300, screen.width() - 365)),
                             min(420, max(255, screen.height() - 160)))
        folders = [(folder, images) for folder in studio.folders
                   if (images := tuple(photo for photo in studio.grouped.get(normalized(folder.path), ()) if photo.is_image))]
        dates = {normalized(folder.path): folder.modified for folder in studio.folders}
        categories = studio.settings.categories
        self.add_images(self, "全部图片", folders)
        if categories:
            self.addSeparator()
        assigned = set()
        for name in studio.settings.category_names(dates):
            members = {normalized(path) for path in categories[name]}
            assigned.update(members)
            self.add_category(name, [(folder, images) for folder, images in folders if normalized(folder.path) in members])
        unfiled = [(folder, images) for folder, images in folders if normalized(folder.path) not in assigned]
        if unfiled:
            self.add_category("未分类", unfiled)

    def add_category(self, title, folders):
        category = self.addMenu(title.replace("&", "&&"))
        tag_widget(category, self)
        category.setToolTipsVisible(True)
        self.add_images(category, "全部图片", folders)
        if folders:
            category.addSeparator()
        duplicate = Counter(folder.path.name for folder, _ in folders)
        for folder, images in folders:
            name = folder.path.name
            title = f"{name}  ·  {folder.location}" if duplicate[name] > 1 else name
            leaf = self.add_images(category, title, [(folder, images)])
            leaf.menuAction().setToolTip(str(folder.path))

    def add_images(self, parent, title, folders):
        leaf = parent.addMenu(title.replace("&", "&&"))
        tag_widget(leaf, self)
        # A disabled placeholder gives the submenu a size until its browser is built.
        placeholder = leaf.addAction("载入图片…")
        placeholder.setEnabled(False)

        def populate():
            leaf.aboutToShow.disconnect(populate)
            leaf.removeAction(placeholder)
            placeholder.deleteLater()
            panel = ImageChoices(leaf, self.studio.thumbs, folders, self.multiple,
                                 self.browser_size, self.choose, index=self.studio.index)
            action = QWidgetAction(leaf)
            action.setDefaultWidget(panel)
            leaf.addAction(action)

        leaf.aboutToShow.connect(populate)
        return leaf

    def choose(self, paths):
        if paths:
            self.paths = paths
            self.close()


def pick_gallery_images(anchor, studio, *, multiple=True):
    menu = GalleryMenu(anchor, studio, multiple=multiple)
    menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))
    selected = menu.paths
    menu.deleteLater()
    return selected
