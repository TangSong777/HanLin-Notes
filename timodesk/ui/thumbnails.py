"""Decode gallery thumbnails and card covers without keeping full-size pixmaps."""
from pathlib import Path

from PyQt5.QtCore import QRect, QSize, Qt
from PyQt5.QtGui import QImageReader, QPainter, QPainterPath, QPixmap


def file_revision(path: Path) -> tuple[int, int, int, int]:
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ino, info.st_ctime_ns


def rounded_thumbnail(path: Path, size: int, radius: int, *, inset: int = 0, cover: bool = False) -> QPixmap:
    reader = QImageReader(str(path))
    original = reader.size()
    dimension = size - 2 * inset
    if not original.isEmpty():
        if cover:
            side = min(original.width(), original.height())
            if original.width() != original.height():
                reader.setClipRect(QRect((original.width() - side) // 2, (original.height() - side) // 2, side, side))
            reader.setScaledSize(QSize(dimension, dimension))
        else:
            scaled = original.scaled(dimension, dimension, Qt.KeepAspectRatio)
            reader.setScaledSize(QSize(max(1, scaled.width()), max(1, scaled.height())))
    image = reader.read()
    if image.isNull():
        raise ValueError("无法读取图片")

    # Some decoders cannot report dimensions before reading.
    if cover and image.width() != image.height():
        side = min(image.width(), image.height())
        image = image.copy((image.width() - side) // 2, (image.height() - side) // 2, side, side)
    scaled = QPixmap.fromImage(image).scaled(dimension, dimension, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    output = QPixmap(size, size)
    output.fill(Qt.transparent)
    painter = QPainter(output)
    painter.setRenderHint(QPainter.Antialiasing)
    shape = QPainterPath()
    shape.addRoundedRect(inset, inset, dimension, dimension, radius, radius)
    painter.setClipPath(shape)
    painter.drawPixmap((size - scaled.width()) // 2, (size - scaled.height()) // 2, scaled)
    painter.end()
    return output
