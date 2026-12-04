# -*- coding: utf-8 -*-
"""搜索结果的顺序要跟随当前的排序方式。"""
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from timodesk.store import Library
from timodesk.ui.main_window import MainWindow

ROOT = Path("worklib_ss")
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
for title in ("C 笔记", "A 笔记", "B 笔记"):
    lib.add_note(t.id, "article", "都有孤独这个词", title)
lib.save()

w = MainWindow(lib)
w.search.setText("孤独")
w._apply_search()

titles = [w.lib.notes[w.note_list.item(i).data(Qt.UserRole)].title for i in range(w.note_list.count())]
check("全部笔记可搜到三条", len(titles) == 3)

w.view = ("topic", t.id)

w.set_sort("title")
w.search.setText("孤独")
w._apply_search()
titles = [w.lib.notes[w.note_list.item(i).data(Qt.UserRole)].title for i in range(w.note_list.count())]
check("按标题排序生效", titles == ["A 笔记", "B 笔记", "C 笔记"])

w.set_sort("updated")
w.search.setText("孤独")
with patch.object(lib, "sorted_notes", side_effect=AssertionError("search sorted the entire library")):
    w._apply_search()
check("切回更新时间", w.note_list.count() == 3)

notes = list(lib.notes.values())
for note in notes:
    note.created_at = note.updated_at = "2026-12-03T09:00:00"
notes[-1].pinned_at = notes[-1].updated_at
plain = [note.id for note in lib.search("孤独")]
old_order = [note.id for note in lib.search("孤独", pool=lib.sorted_notes())]
check("同时间命中时维持置顶优先", plain == old_order and plain[0] == notes[-1].id)
lib.delete_note(notes[0].id)
w.select_nav("trash")
w.search.setText("孤独")
with patch.object(lib, "sorted_notes", side_effect=AssertionError("trash search sorted the entire trash")):
    w._apply_search()
check("回收站搜索只筛选回收站", w.note_list.count() == 1
      and w.note_list.item(0).data(Qt.UserRole) == notes[0].id)

print(f"\ntotal: {ok} / {ok + fail}")
sys.exit(0 if fail == 0 else 1)
