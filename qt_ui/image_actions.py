"""Dialogs for batch image file operations."""

from PySide6.QtWidgets import QDialog, QListWidget, QMessageBox

from image_batch import plan_rename, template_paths

from .dialogs import exec_dialog, message_box
from .widgets import button, field, label, layout, row, set_role


def rename_template(parent, paths):
    dialog = QDialog(parent)
    dialog.setWindowTitle("批量按模板重命名")
    dialog.resize(610, 400)
    box = layout(dialog, margin=16)
    template = field(value="{n:03d}_{stem}")
    template.setAccessibleName("命名模板")
    box.addWidget(template)
    box.addWidget(label("{stem} 原文件名 · {folder} 文件夹名 · {n:03d} 三位序号", "muted"))
    preview = QListWidget()
    box.addWidget(preview, 1)
    status = label("", "muted")
    status.setWordWrap(True)
    box.addWidget(status)
    apply = button("重命名", dialog.accept, role="primary")
    box.addLayout(row(None, button("取消", dialog.reject), apply))

    def update():
        preview.clear()
        text = template.text()
        try:
            pairs = list(template_paths(paths, text))
        except (ValueError, KeyError, IndexError) as error:
            set_role(status, "danger")
            status.setText(str(error))
            apply.setEnabled(False)
            return
        preview.addItems([f"{source.name}  →  {target.name}" for source, target in pairs])
        try:
            plan_rename(paths, text)
        except (ValueError, OSError) as error:
            set_role(status, "danger")
            status.setText(str(error))
            apply.setEnabled(False)
        else:
            changed = sum(1 for source, target in pairs if str(source) != str(target))
            set_role(status, "muted")
            status.setText(f"共 {len(paths)} 项（{changed} 项将改名），保留扩展名并同步重命名同名 TXT。")
            apply.setEnabled(True)

    template.textChanged.connect(update)
    update()
    value = template.text() if exec_dialog(dialog) else None
    dialog.deleteLater()
    return value


def strip_output(parent, count, skipped):
    details = (f"去除所选 {count} 张图片的内嵌元数据。\n"
               "新建副本会保存在原文件夹，文件名形如 image_stripped.png。\n"
               "覆盖原图会将结果写回原文件。JPEG 和 AVIF 会重新编码。")
    if skipped:
        details += f"\n其余 {skipped} 项会跳过。"
    dialog = message_box(parent, QMessageBox.Icon.Question, "去除图片元数据", details,
                         QMessageBox.StandardButton.Cancel)
    copy = dialog.addButton("新建副本", QMessageBox.ButtonRole.AcceptRole)
    overwrite = dialog.addButton("覆盖原图", QMessageBox.ButtonRole.ActionRole)
    dialog.setDefaultButton(copy)
    exec_dialog(dialog)
    clicked = dialog.clickedButton()
    result = "copy" if clicked is copy else "overwrite" if clicked is overwrite else None
    dialog.deleteLater()
    return result
