"""Launch the Qt workspace."""

import argparse
import gc
import os
import sys
from pathlib import Path

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

from qt_ui.main_window import MainWindow
from studio_version import VERSION


def main():
    parser = argparse.ArgumentParser(description="图片管理工具 · Studio")
    parser.add_argument("--version", action="version", version=f"Image Manager Studio {VERSION}")
    parser.add_argument("--data-dir", type=Path, help="设置和 SQLite 索引所在目录")
    args = parser.parse_args()
    if args.data_dir is not None:
        os.environ["IMAGE_MANAGER_DATA"] = str(args.data_dir.resolve())
    # Work around a CPython 3.14 + PySide6 6.12 access violation when cyclic GC
    # triggers on a background worker thread and finalizes Qt/Shiboken wrappers
    # off the GUI thread: disable automatic cyclic GC and run it on the GUI thread.
    gc.disable()
    # Qt's file chooser opens its own confirmation boxes. Keep them themeable too.
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Image Manager Studio")
    app.setApplicationVersion(VERSION)
    icon_file = Path(__file__).resolve().with_name("icon.ico")
    if not icon_file.is_file():
        icon_file = icon_file.with_name("app-icon-v2.png")
    if icon_file.is_file():
        from PySide6.QtGui import QIcon
        app.setWindowIcon(QIcon(str(icon_file)))
    gc_timer = QTimer(app)
    gc_timer.setInterval(400)
    gc_timer.timeout.connect(gc.collect)
    gc_timer.start()
    window = MainWindow()
    space = app.primaryScreen().availableGeometry()
    window.resize(min(window.width(), space.width() - 32), min(window.height(), space.height() - 52))
    window.show()
    try:
        return app.exec()
    finally:
        gc_timer.stop()
        gc.collect()
        gc.enable()


if __name__ == "__main__":
    raise SystemExit(main())
