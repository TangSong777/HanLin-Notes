"""打开时恢复上次的视图与笔记。"""
import shutil
import sys
from unittest.mock import patch

sys.path.insert(0, ".")
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from timodesk.store import Library
from timodesk.ui.main_window import MainWindow
from timodesk.ui.theme import app_qss

app = QApplication(sys.argv)
app.setStyleSheet(app_qss())

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


shutil.rmtree("worklib_view", ignore_errors=True)
lib = Library("worklib_view").load()
t1 = lib.add_topic("工作")
t2 = lib.add_topic("生活")
n1 = lib.add_note(t1.id, "note", content="周一")
lib.set_content(n1.id, "周一的会议")
n2 = lib.add_note(t2.id, "note", content="买菜")
lib.set_content(n2.id, "买菜和做饭")
lib.save()

# 第一次：停在「生活」主题、选中「买菜」
w1 = MainWindow(lib)
w1.show()
app.processEvents()
for i in range(w1.topic_list.count()):
    if w1.topic_list.item(i).data(0x0100).name == "生活":
        w1.topic_list.setCurrentRow(i)
        break
app.processEvents()
w1.note_list.setCurrentRow(0)
app.processEvents()
check("第一次选中生活", w1.view[0] == "topic" and w1.view[1] == t2.id)
check("第一次选中买菜", w1.editor.note is not None and w1.editor.note.id == n2.id)
w1._save_view()
w1.hide()

# 第二次：新窗口应回到生活 + 买菜
w2 = MainWindow(lib)
w2.show()
app.processEvents()
check("恢复主题", w2.view == ("topic", t2.id))
check("恢复笔记", w2.editor.note is not None and w2.editor.note.id == n2.id)

with patch.object(w2, "_show_note_actions") as actions:
    QTest.keyClick(w2.note_list, Qt.Key_F10, Qt.ShiftModifier)
    QTest.keyClick(w2.note_list, Qt.Key_Menu)
    card = w2.note_list.currentItem()
    anchor = w2.note_list.viewport().mapToGlobal(w2.note_list.visualItemRect(card).center())
    check("键盘菜单操作当前笔记并贴在卡片旁",
          actions.call_count == 2 and all(call.args == (n2, anchor) for call in actions.call_args_list))

# 静默登录期间不创建旧库的卡片、预览，也不把未显示的空窗口写回。
w2._open_grid_note(w2.note_list.currentItem())
w2._save_view()
w2._save_geometry()
saved = w2.settings.data.copy()
hidden = MainWindow(lib, silent=True, settings=w2.settings)
check("静默启动共用同一份配置", hidden.settings is w2.settings and hidden.autosync.settings is w2.settings)
app.processEvents()
check("静默登录暂缓列表和正文", not hidden.isVisible() and hidden.note_list.count() == 0
      and hidden.editor.note is None and not hidden.editor.preview.toPlainText())
hidden.move(30, 40)
hidden.close()
silent = MainWindow(lib, silent=True)
check("未显示就退出仍保留视图和窗口位置", silent.settings.data == saved)
lib.set_content(n2.id, "同步后买菜")
lib.save()
silent._reload_library()
check("同步后仍等待唤回", silent.note_list.count() == 0 and silent.editor.note is None)
with patch.object(silent.editor, "_refresh_preview", wraps=silent.editor._refresh_preview) as render:
    silent.show()
    app.processEvents()
    check("首次显示恢复最新主题和正文", silent.view == ("topic", t2.id)
          and silent.workspace.currentWidget() is silent.document_page
          and silent.editor.note.id == n2.id and "同步后买菜" in silent.editor.preview.toPlainText())
    silent.hide()
    silent.show()
    app.processEvents()
    check("重复唤回只渲染一次", render.call_count == 1)
silent.close()

# 切到归档视图后再开
w2.select_nav("archived")
app.processEvents()
w2._save_view()
w3 = MainWindow(lib)
check("恢复归档视图", w3.view[0] == "archived")

# 主题被删 → 回退全部
w3.view = ("topic", "不存在的主题")
w3._save_view()
w4 = MainWindow(lib)
check("主题没了回退全部", w4.view[0] == "all")

# last_note 不存在 → 不崩
lib.settings_dummy = None
w4.settings.set("last_note", "no-such-note")
w5 = MainWindow(lib)
check("笔记不存在也不崩", w5.editor.note is None)

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
