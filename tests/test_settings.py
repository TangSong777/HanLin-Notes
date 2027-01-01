# -*- coding: utf-8 -*-
"""偏好设置对话框：读初值、写入、排序联动。"""
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtCore import QPoint, QRect, QTimer, Qt
from PyQt5.QtWidgets import QApplication, QPushButton, QTabWidget

from timodesk.settings import Settings
from timodesk.store import Library
from timodesk.ui.dialogs import SettingsDialog
from timodesk.ui.main_window import MainWindow
from timodesk.ui import motion, theme
from timodesk.ui.theme import C, available_text_fonts

ROOT = Path("worklib_set")
shutil.rmtree(ROOT, ignore_errors=True)
app = QApplication.instance() or QApplication(sys.argv)

ok = fail = 0


def check(name, cond):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS {name}")
    else:
        fail += 1
        print(f"  FAIL {name}")


lib = Library(ROOT).load()
t = lib.add_topic("测试")
lib.add_note(t.id, "note", "内容", None)
lib.save()
st = Settings(ROOT)

dlg = SettingsDialog(None, st, "dark", "title")
tabs = dlg.findChild(QTabWidget)
check("继承无边框对话框", type(dlg).__mro__[1].__name__ == "FramelessDialog")
check("设置分类使用手形指针", tabs.tabBar().cursor().shape() == Qt.PointingHandCursor)
check("设置分类提供按下反馈", "QTabBar::tab:pressed" in theme.app_qss())
check("读取外观初值", dlg.cmb_theme.currentData() == "dark")
check("读取排序初值", dlg.cmb_sort.currentData() == "title")
check("回收站默认 0", dlg.spin_trash.value() == 0)
check("新外观和滚轮设置默认值", dlg.spin_font_size.value() == 16
      and dlg.chk_animations.isChecked() and dlg.cmb_wheel.currentData() == 1.0)

dlg.spin_trash.setValue(45)
dlg.cmb_theme.setCurrentIndex(dlg.cmb_theme.findData("light"))
dlg.cmb_sort.setCurrentIndex(dlg.cmb_sort.findData("created"))
dlg.spin_font_size.setValue(20)
dlg.chk_animations.setChecked(False)
dlg.cmb_wheel.setCurrentIndex(dlg.cmb_wheel.findData(0.75))
dlg.apply()
check("写入回收站天数", st.get("trash_days") == 45)
check("写入外观", st.get("theme_mode") == "light")
check("写入排序", st.get("sort_mode") == "created")
check("标记主题变更", dlg.theme_changed is True)
check("外观和滚轮设置一起持久保存", Settings(ROOT).get("reading_size") == 20
      and st.get("animations_enabled") is False and st.get("wheel_multiplier") == 0.75)

st.set("theme_mode", "light")
dlg2 = SettingsDialog(None, st, "light", "created")
dlg2.cmb_theme.setCurrentIndex(dlg2.cmb_theme.findData("light"))
check("没改主题不算变更", dlg2.theme_changed is False)

before = st.path.read_bytes()
dlg2.cmb_theme.setCurrentIndex(dlg2.cmb_theme.findData("dark"))
dlg2.cmb_sort.setCurrentIndex(dlg2.cmb_sort.findData("title"))
dlg2.spin_trash.setValue(3)
dlg2.spin_font_size.setValue(24)
dlg2.chk_animations.setChecked(True)
dlg2.cmb_wheel.setCurrentIndex(dlg2.cmb_wheel.findData(1.5))
dlg2.reject()
check("取消保留全部设置", st.path.read_bytes() == before and st.get("theme_mode") == "light"
      and st.get("reading_size") == 20 and st.get("animations_enabled") is False)

with patch("timodesk.file_io.replace_retry", side_effect=PermissionError("测试：文件被占用")):
    dlg2.accept()
    check("保存失败后仍保留草稿并显示提示", dlg2.cmb_theme.currentData() == "dark" and not dlg2.message.isHidden())
    try:
        st.drop("theme_mode")
    except PermissionError:
        pass
    check("保存和移除失败时保持磁盘及内存原值", st.path.read_bytes() == before and st.get("theme_mode") == "light")
    check("失败后清理本次临时设置文件", not list(ROOT.glob(".settings-*.tmp")))

replace = os.replace
attempts = []


def busy_once(source, target):
    attempts.append((source, target))
    if len(attempts) == 1:
        raise PermissionError("测试：索引器短暂占用")
    return replace(source, target)


with patch("timodesk.file_io.os.replace", side_effect=busy_once):
    dlg2.accept()
check("短暂占用后以原草稿原子提交一次", len(attempts) >= 2 and all(pair == attempts[0] for pair in attempts)
      and Settings(ROOT).get("theme_mode") == "dark" and not list(ROOT.glob(".settings-*.tmp")))
check("解除占用后可重试草稿", st.get("theme_mode") == "dark" and st.get("trash_days") == 3)
check("重试保存新增设置", st.get("reading_size") == 24 and st.get("animations_enabled") is True
      and st.get("wheel_multiplier") == 1.5)
st.set("theme_mode", "light")

for value in (None, "无效", float("inf"), float("nan")):
    st.set("reading_size", value)
    invalid = SettingsDialog(None, st, "light", "created")
    check(f"非法字号 {value} 恢复默认", invalid.spin_font_size.value() == theme.set_reading_size(value) == 16)
    invalid.reject()
st.set("reading_size", 16)

w = MainWindow(lib)
w.settings.set("sort_mode", "updated")
check("主窗口能打开设置", hasattr(w, "open_settings"))

with patch.object(w, "screen", return_value=SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 324, 302))):
    narrow = SettingsDialog(w, st, "light", "updated", 2)
narrow.move(20, 20)
with patch("timodesk.ui.title_bar.motion_enabled", return_value=False):
    narrow.show()
app.processEvents()
section = narrow.findChild(QTabWidget).currentWidget()
data_buttons = [b for b in section.findChildren(QPushButton) if b.text() in ("打开数据文件夹", "本地备份…")]
check("窄工作区的数据按钮不超出滚动区宽度",
      len(data_buttons) == 2 and all(
          b.mapTo(section.viewport(), QPoint(b.width(), 0)).x() <= section.viewport().width() for b in data_buttons
      ))
details = "路径无法写入 " + "目录/" * 180
with patch.object(st, "update", side_effect=PermissionError(details)):
    narrow.accept()
app.processEvents()
done = next(b for b in narrow.findChildren(QPushButton) if b.text() == "保存")
check("保存失败详情留在提示中，窄窗口保留操作栏和正文空间",
      narrow.message.toolTip() == details and narrow.message.height() <= 42
      and done.mapTo(narrow, QPoint(0, done.height())).y() <= narrow.height()
      and section.viewport().height() >= 50)
narrow.reject()

font_before = w.settings.get("font_family", "Microsoft YaHei")
other_fonts = [family for _, family in available_text_fonts() if family != font_before]
if other_fonts:
    font = other_fonts[0]

    def select_font():
        dialog = app.activeModalWidget()
        dialog.cmb_font.setCurrentIndex(dialog.cmb_font.findData(font))
        dialog.spin_font_size.setValue(18)
        dialog.chk_animations.setChecked(False)
        dialog.cmb_wheel.setCurrentIndex(dialog.cmb_wheel.findData(0.5))
        dialog.accept()

    QTimer.singleShot(0, select_font)
    w.open_settings()
    check("切换正文字体立即生效", C["font_text"] == font and w.settings.get("font_family") == font)
    w.set_theme("dark")
    check("切换主题保留正文字体", C["font_text"] == font and w.editor.edit.font().family() == font)
    check("编辑和预览字号立即一致", w.editor.edit.font().pixelSize() == w.editor.preview.font().pixelSize() == theme.READING_SIZE == 18)
    check("动画和滚轮选项立即生效", not motion.enabled() and motion._wheel_multiplier == 0.5)

motion.configure()
theme.set_reading_size(16)

if sys.platform == "win32":
    import winreg
    from uuid import uuid4
    from timodesk.startup import StartupEntry

    startup = StartupEntry(r'"C:\测试目录\HanLin-Notes.exe"')
    startup.KEY = "Software\\HanLin-Notes-Test-" + uuid4().hex
    try:
        boot = SettingsDialog(None, st, "light", "title", startup=startup)
        check("登录启动默认开启", boot.chk_start_with_windows.isChecked())
        check("静默启动默认开启", boot.chk_silent_startup.isChecked())
        boot.apply()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.KEY) as key:
            check("默认登录命令带静默参数", winreg.QueryValueEx(key, startup.NAME)[0] == startup.command + " --silent")
        boot.chk_start_with_windows.setChecked(False)
        check("停用自启同时禁用静默选项", not boot.chk_silent_startup.isEnabled())
        boot.apply()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.KEY) as key:
            check("停用自启时移除静默启动项", winreg.QueryInfoKey(key)[1] == 0)
        boot.chk_start_with_windows.setChecked(True)
        boot.chk_silent_startup.setChecked(False)
        boot.apply()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.KEY) as key:
            check("保存启动项使用完整带引号的程序路径",
                  winreg.QueryValueEx(key, startup.NAME) == (startup.command, winreg.REG_SZ))
        boot.chk_start_with_windows.setChecked(False)
        with patch.object(st, "save", side_effect=PermissionError("模拟磁盘写入失败")):
            boot.accept()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.KEY) as key:
            check("保存失败恢复启动项并保留草稿", winreg.QueryValueEx(key, startup.NAME)[0] == startup.command
                  and st.get("start_with_windows") is True and not boot.message.isHidden())
        boot.accept()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.KEY) as key:
            check("关闭开机启动同时移除启动项", winreg.QueryInfoKey(key)[1] == 0
                  and Settings(ROOT).get("start_with_windows") is False)
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, startup.KEY)

print(f"\ntotal: {ok} / {ok + fail}")
sys.exit(0 if fail == 0 else 1)
