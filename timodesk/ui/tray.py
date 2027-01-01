"""寒淋笔记的通知区图标与菜单。"""
from __future__ import annotations

import sys

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import QAction, QApplication, QSystemTrayIcon

from .title_bar import app_icon
from .tray_menu import TrayMenu


def _native_visible(widget):
    import ctypes

    return bool(ctypes.windll.user32.IsWindowVisible(ctypes.c_void_p(int(widget.winId()))))


class TrayIcon(QSystemTrayIcon):
    """托盘图标：左键唤出主窗口，右键展开菜单。"""

    window_shown = pyqtSignal()
    open_requested = pyqtSignal()
    quit_requested = pyqtSignal()

    def __init__(self, window, parent=None):
        super().__init__(app_icon(), parent)
        self.window = window
        self.setToolTip("寒淋笔记·HanLin-Notes")

        menu = TrayMenu()
        act_new = QAction("新建笔记", menu)
        act_new.setData("plus")
        act_new.triggered.connect(self.new_note)
        menu.addAction(act_new)

        act_show = QAction("显示窗口", menu)
        act_show.triggered.connect(self.toggle_window)
        menu.addAction(act_show)

        act_settings = QAction("设置…", menu)
        act_settings.setData("settings")
        act_settings.triggered.connect(self.open_settings)
        menu.addAction(act_settings)

        menu.addSeparator()

        act_quit = QAction("退出 HanLin-Notes", menu)
        act_quit.setData("exit")
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)

        def refresh_menu():
            ready = self.window is not None
            act_new.setVisible(ready)
            act_settings.setVisible(ready)
            visible = ready and self.window.isVisible() and not self.window.isMinimized()
            label = "隐藏窗口" if visible else "显示窗口"
            act_show.setText(label if ready else "打开笔记库")
            act_show.setData("eye-off" if visible else "eye")

        self._refresh_menu = refresh_menu
        refresh_menu()
        menu.aboutToShow.connect(refresh_menu)

        if sys.platform != "win32":
            self.setContextMenu(menu)
        self._menu = menu  # 防止被回收
        self.activated.connect(self._on_activated)

    # ---------------- 行为 ----------------
    def attach_window(self, window):
        self.window = window
        self._refresh_menu()

    def _on_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_window()
        elif reason == QSystemTrayIcon.Context and sys.platform == "win32":
            anchor = QCursor.pos()
            icon = self.geometry()
            if not icon.isEmpty() and not icon.contains(anchor):
                anchor = icon.center()
            self._menu.popup_at(anchor)

    def show_window(self):
        w = self.window
        if w is None:
            self.open_requested.emit()
            return False
        if w.isMinimized():
            w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
        if not w._on_screen():
            w._center_on_screen()
        if sys.platform == "win32" and w.isVisible() and not _native_visible(w):
            w.hide()
        w.show()
        self.window_shown.emit()
        target = QApplication.activeModalWidget() or w
        target.raise_()
        target.activateWindow()
        return _native_visible(target) if sys.platform == "win32" else target.isVisible()

    def toggle_window(self):
        if self.window is not None and self.window.isVisible() and not self.window.isMinimized():
            self.window.hide()
        else:
            self.show_window()

    def new_note(self):
        self.show_window()
        QApplication.processEvents()
        w = self.window
        if w is not None and hasattr(w, "new_note"):
            w.new_note()

    def open_settings(self):
        self.show_window()
        if self.window is not None:
            self.window.open_settings()

    def detach(self):
        self.hide()
        self.setContextMenu(None)
        self._menu.close()
        self._menu.deleteLater()
        self.window = None

    def quit_app(self):
        w = self.window
        if QApplication.activeModalWidget() is not None:
            return
        if w is None:
            self.quit_requested.emit()
            return
        if getattr(w, "autosync", None) is not None and w.autosync.running():
            self.show_window()
            w._toast("后台同步正在运行，请完成后再退出。")
            return
        w._quitting = True
        if not w.close():
            w._quitting = False
            self.show_window()
            return
        self.hide()
        QApplication.quit()
