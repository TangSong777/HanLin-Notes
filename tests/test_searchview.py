#!/usr/bin/env python
"""搜索后切换视图：搜索应被清掉，列表回到该视图的完整内容。"""
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, ".")
from PyQt5.QtCore import QElapsedTimer, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from timodesk.store import Library
from timodesk.ui.main_window import MainWindow

app = QApplication([])
ok = 0
total = 0


def check(name, cond):
    global ok, total
    total += 1
    if cond:
        ok += 1
        print(f"  PASS {name}")
    else:
        print(f"  FAIL {name}")


root = Path("worklib_sv")
shutil.rmtree(root, ignore_errors=True)
lib = Library(root).load()
t1 = lib.add_topic("甲").id
t2 = lib.add_topic("乙").id
a = lib.add_note(t1, "note", "孤独的旅人", None)
b = lib.add_note(t1, "note", "普通内容", None)
c = lib.add_note(t2, "note", "另一条孤独", None)
lib.archive_note(b.id)
lib.save()

w = MainWindow(lib)
app.processEvents()

# 搜索
w.search.setText("孤独")
with patch.object(w.editor, "_refresh_preview", wraps=w.editor._refresh_preview) as render:
    w._apply_search()
    check("网格预选不渲染隐藏的预览", render.call_count == 0)
    w._open_search_result()
    check("打开命中笔记才渲染并高亮", render.call_count == 1 and len(w.editor.preview.extraSelections()) == 1)
    w._show_library()
app.processEvents()
check("搜索命中 2 条", w.note_list.count() == 2)
check("标题显示搜索词", "搜索" in w.header_label.text())

# 切到归档
w.select_nav("archived")
app.processEvents()
check("切视图后搜索框清空", w.search.text() == "")
check("切视图后标题不再显示搜索", "搜索" not in w.header_label.text())
check("归档视图只剩 1 条", w.note_list.count() == 1)

# 搜索后点主题
w.search.setText("孤独")
w._apply_search()
app.processEvents()
check("再次搜索 2 条", w.note_list.count() == 2)
row = next(i for i in range(w.topic_list.count()) if w.topic_list.item(i).data(0x0100).id == t2)
w.topic_list.setCurrentRow(row)
app.processEvents()
check("点主题后搜索清空", w.search.text() == "")
check("主题视图 1 条", w.note_list.count() == 1)

w.show()
w.activateWindow()
w.search.setFocus()
app.processEvents()


def press(widget, key, modifiers=Qt.NoModifier):
    QTest.keyClick(widget, key, modifiers)
    app.processEvents()


for term in ("孤独", "没有命中"):
    w.search.setFocus()
    w.search.setText(term)
    w._apply_search()
    with patch.object(w, "_reload_notes", wraps=w._reload_notes) as reload:
        press(w.search, Qt.Key_Escape)
        check(f"Esc 一次恢复主题列表（{term}）", reload.call_count == 1 and w.note_list.count() == 1
              and not w.search.text() and w.note_list.hasFocus())

w.search.setFocus()
with patch.object(w, "_reload_notes", wraps=w._reload_notes) as reload:
    press(w.search, Qt.Key_Escape)
    check("空搜索退出只转移焦点", not reload.called and w.note_list.hasFocus())
    w.search.setFocus()
    w.search.setText("孤独")
    press(w.search, Qt.Key_Escape)
    check("未显示的搜索可以直接取消", not reload.called and not w._search_timer.isActive())

w.search.setFocus()
w.search.setText("孤独")
press(w.search, Qt.Key_F, Qt.ControlModifier)
check("Ctrl+F 选中已有搜索词", w.search.selectedText() == "孤独")
press(w.search, Qt.Key_Down)
check("按下键立即进入新搜索首项", w.note_list.count() == 2 and w.note_list.currentRow() == 0
      and w.note_list.hasFocus() and not w._search_timer.isActive())
press(w.note_list, Qt.Key_Up)
check("首项上键返回搜索框", w.search.hasFocus() and w.search.selectedText() == "孤独")
press(w.search, Qt.Key_Up)
check("上键从末项开始浏览", w.note_list.currentRow() == 1 and w.note_list.hasFocus())
opened = w.note_list.currentItem().data(Qt.UserRole)
press(w.note_list, Qt.Key_Return)
check("回车打开当前卡片", w.workspace.currentWidget() is w.document_page and w.editor.note.id == opened)
press(w.editor.edit, Qt.Key_F, Qt.ControlModifier | Qt.ShiftModifier)
check("文档页直接全库搜索", w.search.hasFocus() and w.search.selectedText() == "孤独")
w.search.setText("没有命中")
press(w.search, Qt.Key_Up)
press(w.search, Qt.Key_Return)
check("零结果不误开旧卡片", w.note_list.count() == 0 and w.search.hasFocus()
      and w.workspace.currentWidget() is w.library_page)

w.search.setText("孤独")
press(w.search, Qt.Key_Down)
w.search.setFocus()
w.search.clear()
press(w.search, Qt.Key_Escape)
check("搜索已清空但尚未刷新时 Esc 仍还原列表", w.note_list.count() == 1 and not w._search_timer.isActive())
w.search.setFocus()
w.search.setText("孤独")
with patch.object(w, "save_now", return_value=False), patch.object(w, "_open_grid_note") as opened:
    press(w.search, Qt.Key_Return)
    press(w.search, Qt.Key_Up)
    check("保存失败不移动焦点或打开旧笔记", not opened.called and w.search.hasFocus() and w.note_list.count() == 1)
press(w.search, Qt.Key_Up)
check("保存恢复后可以重试原查询", w.note_list.count() == 2 and w.note_list.currentRow() == 1)
press(w.note_list, Qt.Key_Escape)
check("列表 Esc 也能清空搜索", w.note_list.hasFocus() and w.note_list.count() == 1 and not w.search.text())

w.selection_button.click()
w.search.setFocus()
w.search.setText("孤独")
press(w.search, Qt.Key_Up)
check("多选模式定位不勾选卡片", w.note_list.currentRow() == 1 and not w.note_list.selectedItems())
w.search.setFocus()
press(w.search, Qt.Key_Return)
check("多选模式回车留在列表", w.workspace.currentWidget() is w.library_page
      and not w.note_list.selectedItems() and w.note_list.hasFocus())
press(w.note_list, Qt.Key_Space)
check("空格勾选当前卡片", len(w.note_list.selectedItems()) == 1 and w.note_list.itemDelegate().show_checks)
w.selection_button.click()
check("结束多选收起勾选图标", not w.note_list.itemDelegate().show_checks)

w.search.setFocus()
QApplication.sendEvent(w.search, QInputMethodEvent("pin", []))
with patch.object(w, "_focus_result") as move, patch.object(w, "_reset_search") as clear:
    press(w.search, Qt.Key_Down)
    press(w.search, Qt.Key_Escape)
    check("拼音预编辑阶段方向键和 Esc 留给输入法", not move.called and not clear.called)
QApplication.sendEvent(w.search, QInputMethodEvent())
press(w.search, Qt.Key_Down)
check("预编辑结束恢复导航", w.note_list.hasFocus())

# A click may reach a card that still belongs to the previous query.
w.search.setFocus()
w.search.setText("旅人")
old = next(w.note_list.item(i) for i in range(2) if w.note_list.item(i).data(Qt.UserRole) == c.id)
QTest.mouseClick(w.note_list.viewport(), Qt.LeftButton, pos=w.note_list.visualItemRect(old).center())
app.processEvents()
check("旧卡片不在新结果时留在列表", w.workspace.currentWidget() is w.library_page and w.search.hasFocus()
      and not w._search_timer.isActive() and w.note_list.count() == 1)
w.search.setText("孤独")
target = w.note_list.item(0)
QTest.mouseClick(w.note_list.viewport(), Qt.LeftButton, pos=w.note_list.visualItemRect(target).center())
app.processEvents()
check("新结果中仍有点击项则按笔记 ID 打开", w.workspace.currentWidget() is w.document_page
      and w.editor.note.id == a.id and not w._search_timer.isActive())

w._show_library()
for i in range(180):
    lib.add_note(t1, "note", f"批次测试 {i}", None)
w.search.setFocus()
w.search.setText("批次测试")
press(w.search, Qt.Key_Up)
deadline = QElapsedTimer()
deadline.start()
while w._pending_reveal is not None and deadline.elapsed() < 1000:
    app.processEvents()
last = w.note_list.currentItem()
check("分批布局完成后末项在可视范围", w.note_list.currentRow() == 179
      and w.note_list.viewport().rect().intersects(w.note_list.visualItemRect(last)))
w.search.setFocus()
w.search.setText("批次测试 1")
QTest.keyClick(w.search, Qt.Key_Up)
w.search.setFocus()
w.search.setText("孤独")
press(w.search, Qt.Key_Down)
app.processEvents()
check("旧布局完成时不再滚动新结果", w._pending_reveal is None and w.note_list.currentRow() == 0
      and w.note_list.verticalScrollBar().value() == 0 and w.note_list.count() == 2)
w.hide()

print(f"\ntotal: {ok} / {total}")
sys.exit(0 if ok == total else 1)
