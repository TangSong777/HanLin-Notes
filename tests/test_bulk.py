"""多选批量操作与右键菜单健壮性。"""
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, ".")
from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PyQt5.QtWidgets import QApplication, QMenu

from timodesk.store import Library
from timodesk.ui.main_window import MainWindow

app = QApplication(sys.argv)
root = Path("worklib_bulk")
# 每次都从干净的库开始，否则上一轮把笔记移走/归档后 ids 会是空的
shutil.rmtree(root, ignore_errors=True)
lib = Library(root).load()
if not lib.topics:
    a = lib.add_topic("批量甲")
    b = lib.add_topic("批量乙")
    for i in range(5):
        lib.add_note(a.id, "note", content=f"第{i}条", title=f"T{i}")
    lib.save()
tops = lib.sorted_topics()
a, b = tops[0], tops[1]
ids = [n.id for n in lib.sorted_notes(topic_id=a.id)]

w = MainWindow(lib)
w.resize(1280, 830)
w.show()
app.processEvents()

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


# 1. 批量置顶
w._bulk_apply(ids[:3], "pin")
check("三条已置顶", all(lib.notes[i].pinned_at for i in ids[:3]))
check("其余未置顶", all(not lib.notes[i].pinned_at for i in ids[3:]))
order = lib.sorted_notes(topic_id=a.id)
check("置顶排在最前", all(n.pinned_at for n in order[:3]) and all(not n.pinned_at for n in order[3:]))

# 2. 批量移动到另一主题
w._bulk_apply(ids[:2], "move", b.id)
check("两条移动到乙", all(lib.notes[i].topic_id == b.id for i in ids[:2]))
check("库已落盘", all(Library(root).load().notes[i].topic_id == b.id for i in ids[:2]))

# 3. 批量归档
w._bulk_apply(ids[2:4], "archive")
check("两条已归档", all(lib.notes[i].state == "archived" for i in ids[2:4]))

# 4. 批量删除到回收站 + 恢复
w._bulk_apply(ids[2:4], "delete")
check("两条在回收站", all(lib.notes[i].state == "trash" for i in ids[2:4]))
w.view = ("trash", None)
w._bulk_apply(ids[2:4], "restore")
check("两条已恢复", all(lib.notes[i].state != "trash" for i in ids[2:4]))

# 5. 多选模式
check("列表支持多选", w.note_list.selectionMode() == w.note_list.ExtendedSelection)

# 6. 两种状态的单条菜单只显示适用的回收站操作，取消菜单不改变笔记。
menu_entries = []
original_exec = QMenu.exec_


def cancel_menu(menu, *_args):
    menu_entries.append({action.text() for action in menu.actions()})
    return None


QMenu.exec_ = cancel_menu
try:
    active = lib.notes[ids[0]]
    w._show_note_actions(active, QPoint())
    lib.delete_note(ids[1])
    trashed = lib.notes[ids[1]]
    w._show_note_actions(trashed, QPoint())
    check("正常笔记只提供移入回收站", "删除到回收站" in menu_entries[0] and "从回收站恢复" not in menu_entries[0])
    check("回收站笔记只提供恢复", "从回收站恢复" in menu_entries[1] and "删除到回收站" not in menu_entries[1])
    check("取消菜单时状态保持", active.state == "active" and trashed.state == "trash")
finally:
    QMenu.exec_ = original_exec

# 7. 已置顶卡片排在最前，混选时菜单动作仍按整个选择集判断。
w.select_nav("all")
w.selection_button.click()
pair = [ids[0], ids[4]]
w.undo_stack.clear()


def selected():
    return {item.data(Qt.UserRole) for item in w.note_list.selectedItems()}


def pick(menu, text):
    return next(action for action in menu.actions() if action.text() == text)


for i in range(w.note_list.count()):
    item = w.note_list.item(i)
    item.setSelected(item.data(Qt.UserRole) in pair)
with patch.object(QMenu, "exec_", lambda menu, pos: pick(menu, "置顶 2 条")):
    w._show_batch_actions()
check("混选时置顶全部", all(lib.notes[nid].pinned_at for nid in pair) and selected() == set(pair))
w.undo()
check("只撤销新置顶的卡片", active.pinned_at and not lib.notes[ids[4]].pinned_at and selected() == set(pair))
with patch.object(lib, "save", side_effect=PermissionError("busy")):
    check("写入失败撤回置顶并保留重做", not w._bulk_apply(pair, "pin")
          and not lib.notes[ids[4]].pinned_at and w.undo_stack.can_redo())
    check("写入失败撤回归档", not w._bulk_apply(pair, "archive")
          and all(lib.notes[nid].state == "active" for nid in pair))


def choose_gray(menu, pos):
    return pick(pick(menu, "颜色标记").menu(), "灰")


with patch.object(QMenu, "exec_", choose_gray), patch.object(lib, "save", wraps=lib.save) as save:
    w._show_batch_actions()
    check("批量标色只保存一次", save.call_count == 1 and selected() == set(pair)
          and all(lib.notes[nid].color == "#d4d4d4" for nid in pair))
w.undo()
check("一并撤销标色", all(lib.notes[nid].color is None for nid in pair))

w.selection_button.click()
w._reload_notes(select_id=active.id)
w._open_document(animate=False)
w.editor.edit.setPlainText("保留刚刚输入的内容")
w.editor.btn_pin.click()
check("工具栏取消置顶先保存正文", not active.pinned_at and Library(root).load().content(active.id) == "保留刚刚输入的内容")
w.undo()
check("撤销后工具栏跟随置顶状态", active.pinned_at and w.editor.btn_pin.isChecked())
with patch.object(lib, "save", side_effect=PermissionError("busy")):
    w.editor.btn_color.menu().actions()[2].trigger()
    check("标色失败恢复勾选", active.color is None and w.editor.btn_color.menu().actions()[0].isChecked())

QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
menu_count = len(w.findChildren(QMenu))
with patch.object(QMenu, "exec_", return_value=None):
    for _ in range(5):
        w._show_note_actions(active, QPoint())
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
check("临时菜单随关闭释放", len(w.findChildren(QMenu)) == menu_count)
w.close()
app.processEvents()

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
