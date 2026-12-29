# -*- coding: utf-8 -*-
"""某条笔记的 md 编码坏了/缺失时，整库仍能打开。"""
import shutil
import sys
from pathlib import Path

from PyQt5.QtWidgets import QApplication

from timodesk.store import Library, Note
from timodesk.ui.editor import NoteEditor

ROOT = Path("worklib_bf")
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
a = lib.add_note(t.id, "note", title="正常")
b = lib.add_note(t.id, "note", title="坏编码")
c = lib.add_note(t.id, "note", title="文件丢失")
lib.set_content(a.id, "正常内容")
lib.set_content(b.id, "坏内容")
lib.set_content(c.id, "要删掉的内容")
lib.save()

# 把 b 写成 GBK，把 c 的 md 删掉
lib.note_path(b.id).write_bytes("坏内容——这是 GBK".encode("gbk"))
lib.note_path(c.id).unlink()

lib2 = Library(ROOT).load()
check("整库还能打开", len(lib2.notes) == 3)
check("正常笔记内容正常", lib2.content(a.id) == "正常内容")
check("坏编码笔记有内容", len(lib2.content(b.id)) > 0)
check("坏文件被记下", len(lib2.bad_files) == 2)
check("丢失文件的笔记为空", lib2.content(c.id) == "")

# 再存一次不应把坏内容写回去覆盖
lib2.save()
lib3 = Library(ROOT).load()
check("重载一致", lib3.content(a.id) == "正常内容")

for i in range(260):
    note = Note(f"test{i}", t.id)
    lib3.notes[note.id] = note
    lib3.note_path(note.id).write_text(f"Alpha {i}", encoding="utf-8")
lib3.save()
lib3.vault.init("test-passphrase")
damaged = lib3.note_path("test71")
broken = damaged.read_bytes()[:-1]
damaged.write_bytes(broken)
lib3.load()
check("并行加载时隔离损坏的密文", lib3.content("test259") == "Alpha 259"
      and lib3.unreadable == {"test71"} and damaged.name in lib3.bad_files)
editor = NoteEditor(lib3)
editor.set_note(lib3.notes["test71"])
check("不可读正文以只读方式打开", editor.edit.isReadOnly())
try:
    lib3.set_content("test71", "")
except OSError:
    check("拒绝用空内容覆盖原始密文", damaged.read_bytes() == broken)
else:
    check("拒绝用空内容覆盖原始密文", False)
editor.set_note(lib3.notes["test259"])
check("其他文档仍可编辑", not editor.edit.isReadOnly())
check("多词大小写搜索当前正文", [x.id for x in lib3.search("aLPhA 259")] == ["test259"])
lib3.set_content("test259", "Beta 259")
check("修改后立即搜到新正文", not lib3.search("Alpha 259") and len(lib3.search("beta 259")) == 1)
lib3.vault.write_text(lib3.note_path("test259"), "Gamma 259")
lib3.load()
check("重新读盘后清空旧搜索内容", not lib3.search("beta 259") and len(lib3.search("gamma 259")) == 1)

print(f"\ntotal: {ok} / {ok + fail}")
sys.exit(0 if fail == 0 else 1)
