"""工作台的线条图标与页面切换。"""
from __future__ import annotations

from functools import lru_cache

from PyQt5.QtCore import QByteArray, QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt, QTimer, QVariantAnimation
from PyQt5.QtGui import QIcon, QPainter, QPixmap
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import QGraphicsOpacityEffect, QLabel, QStackedWidget, QWidget

from .hanlin_base import ICONS, METRICS
from .motion import FAST, enabled as motion_enabled
from .theme import C


_ICON_NAMES = {
    "all": "book",
    "archived": "archive",
    "back": "left",
    "add": "plus",
    "article": "file",
    "note": "words",
    "gallery": "image",
    "account": "lock",
    "date": "calendar",
    "chevron-up": "chevron",
    "attention": "info",
}


@lru_cache(maxsize=128)
def glyph_renderer(name: str, color: str) -> QSvgRenderer:
    """工作台和托盘共用 Base 路径，旧笔记类型保留通用文档图标。"""
    path = ICONS.get(_ICON_NAMES.get(name, name), ICONS["file"])
    transform = ' transform="rotate(180 7 7)"' if name in ("chevron-up", "attention") else ""
    data = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 14 14">'
        f'<path d="{path}"{transform} stroke="{color}" stroke-width="{METRICS["size.pen"]}" '
        'stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>'
    )
    return QSvgRenderer(QByteArray(data.encode("ascii")))


@lru_cache(maxsize=256)
def _glyph_image(name: str, color: str) -> QPixmap:
    size = METRICS["size.icon"]
    image = QPixmap((size + 2) * 2, (size + 2) * 2)
    image.setDevicePixelRatio(2)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    glyph_renderer(name, color).render(painter, QRectF(1, 1, size, size))
    painter.end()
    return image


def glyph(name: str, role: str = "muted") -> QIcon:
    icon = QIcon(_glyph_image(name, C[role]))
    icon.addPixmap(_glyph_image(name, C["accent_text"]), QIcon.Selected)
    return icon


class _PageSnapshot(QWidget):
    def __init__(self, parent, pixmap: QPixmap, direction: int):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.pixmap = pixmap
        self.direction = direction
        self.progress = 0.0

    def set_progress(self, fraction):
        self.progress = float(fraction)
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setOpacity(1.0 - self.progress)
        dpr = self.pixmap.devicePixelRatio()
        offset = round(-8 * self.direction * self.progress * dpr) / dpr
        painter.drawPixmap(QPointF(offset, 0), self.pixmap)


class WorkspaceStack(QStackedWidget):
    """给离开的页面做短暂过渡，目标页面从切换时起就可以操作。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._snapshot = None
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(METRICS["motion.move"])
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self._animation.valueChanged.connect(self._advance)
        self._animation.finished.connect(self.clear_transition)

    def open_page(self, page: QWidget, direction: int, *, animate: bool = True) -> None:
        previous = self.currentWidget()
        if previous is page:
            return
        self.clear_transition()
        snapshot = previous.grab() if previous and self.isVisible() and animate and motion_enabled() else QPixmap()
        self.setCurrentWidget(page)
        if snapshot.isNull():
            return
        self._snapshot = _PageSnapshot(self, snapshot, direction)
        self._snapshot.setGeometry(self.rect())
        self._snapshot.show()
        self._snapshot.raise_()
        self._animation.start()

    def _advance(self, fraction):
        if self._snapshot is not None:
            self._snapshot.set_progress(fraction)

    def clear_transition(self) -> None:
        self._animation.stop()
        if self._snapshot is not None:
            self._snapshot.hide()
            self._snapshot.deleteLater()
            self._snapshot = None

    def resizeEvent(self, event):  # noqa: N802
        self.clear_transition()
        super().resizeEvent(event)

    def hideEvent(self, event):  # noqa: N802
        self.clear_transition()
        super().hideEvent(event)


class Notice(QLabel):
    """右下角的短时反馈，无需移动鼠标或切换焦点。"""

    def __init__(self, parent):
        super().__init__(parent, objectName="Notice")
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        self.setMaximumWidth(360)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._dismiss)
        self._opacity = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._opacity)
        self._motion = QPropertyAnimation(self._opacity, b"opacity", self)
        self._motion.setDuration(FAST)
        self._motion.setEasingCurve(QEasingCurve.OutCubic)
        self._motion.finished.connect(self._hide_if_faded)
        self.hide()

    def present(self, text: str, ms: int):
        self._motion.stop()
        self.setText(text)
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()
        self._opacity.setOpacity(1)
        if motion_enabled():
            self._fade(0.25, 1.0)
        self._timer.start(ms)

    def reposition(self):
        self.move(self.parentWidget().width() - self.width() - 32,
                  self.parentWidget().height() - self.height() - 27)

    def _hide_if_faded(self):
        if self._opacity.opacity() <= 0:
            self.hide()

    def _fade(self, start: float, end: float):
        self._motion.stop()
        self._motion.setStartValue(start)
        self._motion.setEndValue(end)
        self._motion.start()

    def _dismiss(self):
        if motion_enabled():
            self._fade(self._opacity.opacity(), 0.0)
        else:
            self.hide()
