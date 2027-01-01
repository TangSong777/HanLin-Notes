# -*- coding: utf-8 -*-
"""写盘失败时不应崩，要提示且状态变「未保存」。"""
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from timodesk.store import Library
from timodesk.ui.main_window import MainWindow
from timodesk.ui.tray import TrayIcon

ROOT = Path("worklib_sf")
shutil.rmtree(ROOT, ignore_errors=True)
app = QApplication.instance() or QApplication(sys.argv)

ok = 0
fail = 0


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
n = lib.add_note(t.id, "note")
other = lib.add_note(t.id, "note", content="第二条笔记")
lib.set_content(n.id, "初始")
lib.save()
extra = lib.add_topic("排序锚点")
before = [(topic.name, topic.order, topic.updated_at) for topic in lib.sorted_topics()]
with patch.object(lib, "save", side_effect=PermissionError("index busy")):
    for label, change in (
        ("主题改名", lambda: lib.rename_topic(t.id, "未保存的名称")),
        ("主题排序", lambda: lib.reorder_topics([extra.id, t.id])),
    ):
        try:
            change()
        except PermissionError:
            check(label + "写入失败恢复原对象和顺序",
                  before == [(item.name, item.order, item.updated_at) for item in lib.sorted_topics()]
                  and lib.topics[t.id] is t)
        else:
            check(label + "应报告写入失败", False)
lib.reorder_topics([extra.id, t.id])
check("重试移动到正确位置", [x.id for x in Library(ROOT).load().sorted_topics()] == [extra.id, t.id])
save = lib.save
w = MainWindow(lib)
w.editor.set_note(lib.notes[n.id])

w._pending_save = (n.id, "改过的内容", None)
w.lib.save = lambda: (_ for _ in ()).throw(OSError("disk full"))
w._flush_save()
check("不崩", True)
check("状态是未保存", w.editor.save_state.text() == "未保存")
check("内存里是新内容", lib.content(n.id) == "改过的内容")
check("只提示一次", w._save_error_shown is True)

# 恢复正常后应能再保存
w._pending_save = (n.id, "恢复后的内容", None)
w.lib.save = save
w._flush_save()
check("恢复后状态已保存", w.editor.save_state.text() == "已保存")

w.show()
w._reload_notes(select_id=n.id)
w._open_document(animate=False)
w.editor.edit.setPlainText("未保存的草稿")
original_row = w.note_list.currentRow()
next_row = next(i for i in range(w.note_list.count()) if w.note_list.item(i).data(Qt.UserRole) == other.id)
counts = len(lib.notes)
with patch.object(lib, "set_content", side_effect=OSError("sharing violation")), patch.object(QApplication, "quit") as quit_app:
    w.note_list.setCurrentRow(next_row)
    w._open_grid_note(w.note_list.item(next_row))
    w._show_library()
    w.select_nav("trash")
    w.search.setText("第二条")
    w.new_note()
    check("切换、新建和搜索都保留原编辑区", w.editor.note is n
          and w.editor.edit.toPlainText() == "未保存的草稿" and len(lib.notes) == counts
          and w.note_list.currentRow() == original_row and not w.search.text()
          and w.workspace.currentWidget() is w.document_page and w.view[0] == "all")
    check("保存失败会取消关闭", not w.close() and w.isVisible() and w.editor.save_state.text() == "未保存")
    tray = TrayIcon(w)
    w.tray = tray
    tray.quit_app()
    check("托盘退出也保留草稿", not quit_app.called and not w._quitting and w.isVisible())
    tray.detach()
    w.tray = None
check("恢复写盘后将原草稿保存到原笔记", w.save_now()
      and lib.note_path(n.id).read_text(encoding="utf-8") == "未保存的草稿"
      and lib.content(other.id) == "第二条笔记")
w._open_grid_note(w.note_list.item(next_row))
check("自动保存恢复后可正常切换", w.editor.note is other)

original = "A\u00a0B\r\n第二行\r\n"
article = lib.add_note(t.id, "article", content=original, title="原标题")
w.editor.set_note(article)
path = lib.note_path(article.id)
with patch.object(lib, "set_content", wraps=lib.set_content) as write_body:
    w.editor.title_edit.setText("只改标题")
    check("仅改标题保留原始正文和历史", w.save_now() and not write_body.called
          and path.read_bytes() == original.encode() and lib.history.count(article.id) == 0
          and Library(ROOT).load().notes[article.id].title == "只改标题")

    w.editor.edit.setPlainText("待保存内容")
    w.editor.title_edit.setText("同时改标题")
    with patch.object(lib, "save", side_effect=OSError("index busy")):
        check("索引占用时保留未保存状态", not w.save_now() and w.editor.save_state.text() == "未保存")
    w.editor.title_edit.setText("重试标题")
    check("重试只补写索引", w.save_now() and write_body.call_count == 1
          and path.read_bytes() == "待保存内容".encode()
          and Library(ROOT).load().notes[article.id].title == "重试标题")

    w.editor.edit.clear()
    with patch.object(lib, "set_content", side_effect=OSError("body busy")):
        check("清空正文写入失败", not w.save_now())
    w.editor.title_edit.setText("清空后改标题")
    check("元数据编辑保留待重试的空正文", w.save_now() and write_body.call_count == 2
          and path.read_bytes() == b"" and Library(ROOT).load().notes[article.id].title == "清空后改标题")
w.close()
print(f"\ntotal: {ok} / {ok + fail}")
sys.exit(0 if fail == 0 else 1)
