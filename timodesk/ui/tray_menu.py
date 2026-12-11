"""Notification-area menu following the HanLin-ToDo tray appearance."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PyQt5.QtCore import QByteArray, QEasingCurve, QLineF, QPoint, QPropertyAnimation, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import QApplication, QMenu

from .motion import enabled as motion_enabled
from .theme import C, is_dark

_OUTER_RADIUS = 8
_ITEM_RADIUS = 5
_BORDER_WIDTH = 1
_MOUSE_PRESSES = (0x0201, 0x0204, 0x0207, 0x020B)

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32")
    _kernel32 = ctypes.WinDLL("kernel32")
    _MouseHook = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    _kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    _user32.SetWindowsHookExW.argtypes = (ctypes.c_int, _MouseHook, wintypes.HMODULE, wintypes.DWORD)
    _user32.SetWindowsHookExW.restype = wintypes.HANDLE
    _user32.UnhookWindowsHookEx.argtypes = (wintypes.HANDLE,)
    _user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    _user32.CallNextHookEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    _user32.CallNextHookEx.restype = ctypes.c_ssize_t
    _user32.WindowFromPhysicalPoint.argtypes = (wintypes.POINT,)
    _user32.WindowFromPhysicalPoint.restype = wintypes.HWND

# Coordinates and strokes match Ui.GlyphGeometry in HanLin-ToDo.
_PATHS = {
    "plus": "M 2,7 H 12 M 7,2 V 12",
    "settings": "M 1,3.5 H 4 M 7,3.5 H 13 M 4,2 H 7 V 5 H 4 Z M 1,10.5 H 7 M 10,10.5 H 13 M 7,9 H 10 V 12 H 7 Z",
    "eye": "M 1.3,7 C 4.2,2.2 9.8,2.2 12.7,7 C 9.8,11.8 4.2,11.8 1.3,7 Z M 8.5,7 A 1.5,1.5 0 0 1 5.5,7 A 1.5,1.5 0 0 1 8.5,7 Z",
    "eye-off": "M 1.3,7 C 2,5.8 3,4.8 4.1,4.3 M 6.2,3.5 C 8.8,3.2 11.1,4.5 12.7,7 C 12,8.2 11,9.2 9.9,9.7 M 7.8,10.5 C 5.2,10.8 2.9,9.5 1.3,7 M 2,2 L 12,12",
    "exit": "M 6,2 H 2.5 V 12 H 6 M 5,7 H 12 M 9.5,4.5 L 12,7 L 9.5,9.5",
}


def _system_setting(code, value, size=0):
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.SystemParametersInfoW(code, size, ctypes.byref(value), 0))


def _high_contrast():
    class HighContrast(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint), ("flags", ctypes.c_uint), ("scheme", ctypes.c_void_p)]

    state = HighContrast(ctypes.sizeof(HighContrast))
    return _system_setting(0x0042, state, state.size) and bool(state.flags & 1)


def _system_color(index):
    bgr = ctypes.windll.user32.GetSysColor(index)
    return QColor(bgr & 255, bgr >> 8 & 255, bgr >> 16 & 255)


class TrayMenu(QMenu):
    def __init__(self):
        super().__init__()
        self.setObjectName("HanLinTrayMenu")
        self.setFont(QFont("Microsoft YaHei UI", 9))
        self.setCursor(Qt.ArrowCursor)
        self.setLayoutDirection(Qt.LeftToRight if sys.platform == "win32" else Qt.RightToLeft)
        # Windows requires a frameless popup for per-pixel alpha.
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setToolTipsVisible(False)
        self.setStyleSheet("""
            QMenu#HanLinTrayMenu { background: transparent; border: 0; padding: 4px 3px;
                                  font: 9pt 'Microsoft YaHei UI'; }
            QMenu#HanLinTrayMenu::item { padding: 2px 9px 2px 33px; min-height: 16px; }
            QMenu#HanLinTrayMenu::separator { height: 7px; margin: 0; }
        """)
        self.fade = QPropertyAnimation(self, b"windowOpacity", self)
        self.fade.setDuration(110)
        self.fade.setStartValue(0.85)
        self.fade.setEndValue(1.0)
        self.fade.setEasingCurve(QEasingCurve.OutCubic)
        self.pressed = None
        self.high_contrast = False
        self.icons = {}
        self._mouse_hook = None
        self._popup_hwnd = None
        self._mouse_callback = _MouseHook(self._outside_press) if sys.platform == "win32" else None

    def popup_at(self, anchor):
        screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        if screen is None:
            self.popup(anchor)
            return
        area = screen.availableGeometry()
        size = self.sizeHint()
        x = max(area.left(), min(anchor.x(), area.right() + 1) - size.width())
        y = max(area.top(), min(anchor.y(), area.bottom() + 1) - size.height())
        self.popup(QPoint(x, y))

    def showEvent(self, event):  # noqa: N802
        self.high_contrast = _high_contrast()
        animate = ctypes.c_int()
        if (not self.high_contrast and motion_enabled() and
                _system_setting(0x1002, animate) and animate.value):  # SPI_GETMENUANIMATION
            self.setWindowOpacity(0.85)
            self.fade.start()
        super().showEvent(event)
        if self._mouse_callback is not None:
            self._popup_hwnd = int(self.winId())
            self._mouse_hook = _user32.SetWindowsHookExW(
                14, self._mouse_callback, _kernel32.GetModuleHandleW(None), 0)  # WH_MOUSE_LL
            QTimer.singleShot(0, self._activate_popup)

    def _activate_popup(self):
        if self.isVisible() and QApplication.activePopupWidget() is self:
            self.activateWindow()

    def _outside_press(self, code, message, data):
        if code == 0 and message in _MOUSE_PRESSES and data and self._mouse_hook:
            # MSLLHOOKSTRUCT starts with a POINT in physical screen pixels.
            point = wintypes.POINT.from_address(data)
            if _user32.WindowFromPhysicalPoint(point) != self._popup_hwnd:
                # Finish closing the Qt popup before Explorer receives this press.
                self.close()
        return _user32.CallNextHookEx(None, code, message, data)

    def hideEvent(self, event):  # noqa: N802
        if self._mouse_hook:
            _user32.UnhookWindowsHookEx(self._mouse_hook)
            self._mouse_hook = None
        self._popup_hwnd = None
        self.fade.stop()
        self.setWindowOpacity(1.0)
        self.pressed = None
        super().hideEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        self.pressed = self.actionAt(event.pos())
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self.pressed = None
        self.update()
        super().mouseReleaseEvent(event)

    def _icon(self, name, color):
        key = name, color.name()
        if key not in self.icons:
            data = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 14 14">'
                    f'<path d="{_PATHS[name]}" stroke="{key[1]}" stroke-width="1.25" '
                    'stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>')
            if len(self.icons) >= 32:
                self.icons.clear()
            self.icons[key] = QSvgRenderer(QByteArray(data.encode("ascii")))
        return self.icons[key]

    def paintEvent(self, event):  # noqa: N802
        dark = is_dark()
        surface, edge, ink, muted, alert, hover, press, line = map(QColor, (
            (C["card"], C["card_border"], C["ink"], C["muted"], C["accent_text"],
             C["hover_bg"], C["press_bg"], C["line"]) if dark else
            ("#FFFCF9", "#E2DFDD", "#3C3C3C", "#736460", "#93444D", "#F9E0DE", "#F5D1CF", "#F1EFEC")
        ))
        if self.high_contrast:
            surface = _system_color(4)  # COLOR_MENU
            edge = _system_color(6)     # COLOR_WINDOWFRAME
            ink = alert = _system_color(7)
            muted = _system_color(17)
            hover = press = _system_color(13)
            line = muted
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(self.font())
        painter.setPen(QPen(edge, _BORDER_WIDTH))
        painter.setBrush(surface)
        inset = _BORDER_WIDTH / 2
        outline_radius = _OUTER_RADIUS - inset
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset),
                                outline_radius, outline_radius)
        for action in self.actions():
            if not action.isVisible():
                continue
            rect = QRectF(self.actionGeometry(action))
            if action.isSeparator():
                painter.setPen(line)
                painter.drawLine(QLineF(rect.left() + 7, rect.center().y(),
                                        rect.right() - 7, rect.center().y()))
                continue
            selected = action.isEnabled() and action == self.activeAction()
            if selected:
                painter.setPen(Qt.NoPen)
                painter.setBrush(press if action == self.pressed else hover)
                painter.drawRoundedRect(rect.adjusted(2, 1, -2, -1), _ITEM_RADIUS, _ITEM_RADIUS)
            name = action.data()
            text_color = muted if not action.isEnabled() else alert if name == "exit" else ink
            icon_color = alert if name == "exit" else muted
            if selected and self.high_contrast:
                text_color = icon_color = _system_color(14)
            if name in _PATHS:
                self._icon(name, icon_color).render(painter, QRectF(rect.left() + 3, rect.center().y() - 7, 14, 14))
            painter.setPen(text_color)
            painter.drawText(rect.adjusted(33, 0, -8, 0), Qt.AlignVCenter | Qt.AlignLeft, action.text())
