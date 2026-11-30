"""Single-colour vector icons shared by all studio panels."""

from functools import lru_cache

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer


PATHS = {
    "library": '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="m3 15 5-5 5 5 3-3 5 5"/><circle cx="16" cy="8" r="1"/>',
    "image_error": '<path d="M13 20H6a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v4M3 15l5-5 4 4m6 0v4m0 3h.01"/><circle cx="16" cy="8" r="1"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
    "grid": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    "tag": '<path d="M3 5v6l9 9a2 2 0 0 0 3 0l5-5a2 2 0 0 0 0-3l-9-9H5a2 2 0 0 0-2 2Z"/><circle cx="7.5" cy="7.5" r="1"/>',
    "edit": '<path d="m4 16 11-11a2.5 2.5 0 0 1 4 4L8 20l-5 1zM13 7l4 4"/>',
    "settings": '<path d="M4 7h16M4 12h16M4 17h16"/><path stroke-width="4" d="M8 7h1m6 5h1m-7 5h1"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
    "moon": '<path d="M20.5 14A8.5 8.5 0 0 1 10 3.5 8.5 8.5 0 1 0 20.5 14Z"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "close": '<path d="m6 6 12 12M18 6 6 18"/>',
    "back": '<path d="m10 5-7 7 7 7M3 12h18"/>',
    "forward": '<path d="m14 5 7 7-7 7M21 12H3"/>',
    "up": '<path d="m5 10 7-7 7 7M12 3v18"/>',
    "chevron": '<path d="m6 9 6 6 6-6"/>',
    "right": '<path d="m9 6 6 6-6 6"/>',
    "left": '<path d="m15 6-6 6 6 6"/>',
    "panel": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
    "refresh": '<path d="M20 8a8 8 0 1 0 0 8m0-13v5h-5"/>',
    "sort": '<path d="M7 4v16m-4-4 4 4 4-4m3-10h7m-7 5h5m-5 5h3"/>',
    "check": '<path d="m5 12 4 4L19 6"/>',
    "star": '<path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9Z"/>',
    "star_fill": '<path fill="currentColor" d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9Z"/>',
    "expand": '<path d="M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5"/>',
    "play": '<path d="m8 5 12 7-12 7z"/>',
    "pause": '<path d="M9 5v14m6-14v14"/>',
    "copy": '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    "send": '<path d="m3 11 17-7-5 17-4-8zm8 2 9-9"/>',
    "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
    "transpose": '<path d="M4 8h16m-4-4 4 4-4 4M20 16H4m4-4-4 4 4 4"/>',
    "undo": '<path d="m9 5-5 5 5 5m-5-5h10a5 5 0 0 1 0 10"/>',
    "redo": '<path d="m15 5 5 5-5 5m5-5H10a5 5 0 0 0 0 10"/>',
    "move": '<path d="M12 3v18M3 12h18M9 6l3-3 3 3m-6 12 3 3 3-3M6 9l-3 3 3 3m12-6 3 3-3 3"/>',
    "crop": '<path d="M7 3v14h14M3 7h14v14"/>',
    "mosaic": '<path d="M4 4h5v5H4zM15 4h5v5h-5zM4 15h5v5H4zM15 15h5v5h-5zM9 9h6v6H9z"/>',
    "eraser": '<path d="m5 12 8-8a2 2 0 0 1 3 0l4 4a2 2 0 0 1 0 3l-9 9H9l-4-4a3 3 0 0 1 0-4Zm4-4 8 8M11 20h10"/>',
    "text": '<path d="M4 6V4h16v2m-8-2v16m-4 0h8"/>',
    "person": '<circle cx="12" cy="7" r="3"/><path d="M5 20v-2a7 7 0 0 1 14 0v2"/>',
    "trash": '<path d="M4 6h16M9 6V4h6v2m3 0-1 14H7L6 6m4 4v6m4-6v6"/>',
    "filter": '<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',
    "eye": '<path d="M2 12s3-6 10-6 10 6 10 6-3 6-10 6-10-6-10-6Z"/><circle cx="12" cy="12" r="2.5"/>',
    # darkroom skin: a print frame mark with a lens dot
    "aperture": '<path d="M3 8V4h4M17 4h4v4M21 16v4h-4M7 20H3v-4"/><circle cx="12" cy="12" r="2.4"/>',
    # atelier skin: a neutral proof-sheet registration mark
    "proof": '<path d="M3 8V4h4M17 4h4v4M21 16v4h-4M7 20H3v-4"/><rect x="8.5" y="8.5" width="7" height="7" rx="0.8"/>',
}


def svg(name, color):
    drawing = PATHS[name].replace("currentColor", color)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{color}" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">'
            f'{drawing}</svg>')


@lru_cache(maxsize=240)
def icon(name, color, size=20):
    renderer = QSvgRenderer(QByteArray(svg(name, color).encode()))
    result = QIcon()
    for density in (1, 2, 3):
        pixmap = QPixmap(size * density, size * density)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        pixmap.setDevicePixelRatio(density)
        result.addPixmap(pixmap)
    return result
