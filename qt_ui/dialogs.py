"""Studio dialogs with a shared title-bar theme and cancel-button style."""

from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QColorDialog, QDialogButtonBox, QFileDialog, QInputDialog, QMessageBox, QToolButton

from .icons import icon
from .theme import color_title_bar, colors, tag_widget


def prepare_dialog(dialog):
    parent = dialog.parentWidget()
    source = parent.window() if parent else None
    tag_widget(dialog, source)
    mode = dialog.property("studioTheme") or "dark"
    skin = dialog.property("studioSkin")
    dialog.setProperty("studioDialogPrepared", True)
    style_dialog_buttons(dialog)
    if isinstance(dialog, QFileDialog):
        style_directory_navigation(dialog)
    color_title_bar(dialog, mode, skin)
    return dialog


def style_dialog_buttons(dialog):
    file_confirmation = isinstance(dialog, QMessageBox) and isinstance(dialog.parentWidget(), QFileDialog)
    roles = [(QDialogButtonBox.StandardButton.Cancel, "cancel")]
    if file_confirmation:
        roles.append((QDialogButtonBox.StandardButton.No, "cancel"))
    for box in dialog.findChildren(QDialogButtonBox):
        for standard, role in roles:
            button = box.button(standard)
            if button is not None and button.property("role") != role:
                button.setProperty("role", role)
                button.style().unpolish(button)
                button.style().polish(button)


def style_directory_navigation(dialog):
    palette = colors(dialog)
    size = QSize(17, 17)
    for object_name, glyph in (("backButton", "back"), ("forwardButton", "forward"), ("toParentButton", "up")):
        button = dialog.findChild(QToolButton, object_name)
        if button is not None:
            themed = QIcon(icon(glyph, palette.text, size.width()))
            muted = icon(glyph, palette.muted, size.width())
            for density in (1, 2, 3):
                themed.addPixmap(muted.pixmap(size, density), QIcon.Mode.Disabled)
            button.setIconSize(size)
            button.setIcon(themed)


def exec_dialog(dialog):
    return prepare_dialog(dialog).exec()


def input_dialog(parent, title, prompt):
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(prompt)
    dialog.setOkButtonText("确定")
    dialog.setCancelButtonText("取消")
    return dialog


def ask_text(parent, title, prompt, text=""):
    dialog = input_dialog(parent, title, prompt)
    dialog.setTextValue(text)
    accepted = bool(exec_dialog(dialog))
    value = dialog.textValue()
    dialog.deleteLater()
    return value, accepted


def ask_item(parent, title, prompt, items):
    dialog = input_dialog(parent, title, prompt)
    dialog.setComboBoxItems(items)
    dialog.setComboBoxEditable(False)
    if items:
        dialog.setTextValue(items[0])
    accepted = bool(exec_dialog(dialog))
    value = dialog.textValue()
    dialog.deleteLater()
    return value, accepted


def message_box(parent, icon, title, text, buttons):
    dialog = QMessageBox(icon, title, text, buttons, parent)
    dialog.setOption(QMessageBox.Option.DontUseNativeDialog)
    cancel = dialog.button(QMessageBox.StandardButton.Cancel)
    if cancel is not None:
        cancel.setText("取消")
    return dialog


def confirm(parent, title, text, *, default_yes=True):
    yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
    dialog = message_box(parent, QMessageBox.Icon.Question, title, text, yes | cancel)
    dialog.button(yes).setText("确定")
    dialog.setDefaultButton(yes if default_yes else cancel)
    accepted = exec_dialog(dialog) == yes
    dialog.deleteLater()
    return accepted


def file_dialog(parent, title):
    dialog = QFileDialog(parent)
    dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
    dialog.setWindowTitle(title)
    dialog.setLabelText(QFileDialog.DialogLabel.Reject, "取消")
    return dialog


def choose_directory(parent, title, initial=""):
    dialog = file_dialog(parent, title)
    dialog.setFileMode(QFileDialog.FileMode.Directory)
    dialog.setOption(QFileDialog.Option.ShowDirsOnly)
    dialog.setLabelText(QFileDialog.DialogLabel.Accept, "选择文件夹")
    if initial:
        dialog.setDirectory(str(initial))
    paths = dialog.selectedFiles() if exec_dialog(dialog) else []
    dialog.deleteLater()
    return paths[0] if paths else ""


def choose_save_file(parent, title, initial, formats):
    initial = Path(initial)
    dialog = file_dialog(parent, title)
    dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
    dialog.setFileMode(QFileDialog.FileMode.AnyFile)
    dialog.setOption(QFileDialog.Option.DontConfirmOverwrite)
    dialog.setDirectory(str(initial.parent))
    dialog.selectFile(initial.name)
    dialog.setNameFilters([name for name, _ in formats])
    dialog.setLabelText(QFileDialog.DialogLabel.Accept, "保存")
    target = None
    while exec_dialog(dialog):
        paths = dialog.selectedFiles()
        if not paths:
            break
        path = Path(paths[0])
        if not path.suffix:
            path = path.with_suffix(dict(formats).get(dialog.selectedNameFilter(), formats[0][1]))
        if not path.exists() or confirm(parent, "替换现有文件", f"「{path.name}」已存在。要替换这个文件吗？"):
            target = path
            break
    dialog.deleteLater()
    return target


def choose_color(parent, title, initial):
    dialog = QColorDialog(QColor(initial), parent)
    dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog)
    dialog.setWindowTitle(title)
    color = dialog.selectedColor() if exec_dialog(dialog) else QColor()
    dialog.deleteLater()
    return color
