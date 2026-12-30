# -*- coding: utf-8 -*-
"""清理未被引用的附件。"""
import shutil
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from PyQt5.QtCore import QMimeData, Qt, QUrl
from PyQt5.QtGui import QImage, QTextDocument
from PyQt5.QtWidgets import QApplication

from timodesk.store import Library
from timodesk.ui.main_window import MainWindow

ROOT = Path("worklib_at")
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
t = lib.add_topic("主题")

p1 = ROOT / "used.png"; p1.write_bytes(b"a" * 10)
p2 = ROOT / "orphan.png"; p2.write_bytes(b"b" * 20)
p3 = ROOT / "gallery.png"; p3.write_bytes(b"c" * 30)
rel1 = lib.import_attachment(str(p1))
rel2 = lib.import_attachment(str(p2))
rel3 = lib.import_attachment(str(p3))

n = lib.add_note(t.id, "note")
lib.set_content(n.id, f"![](  {rel1}  )\n")
g = lib.add_note(t.id, "gallery")
g.images = [rel3]
lib.update_note(g)
lib.save()

unused = lib.unused_attachments()
check("只认出一个孤立附件", len(unused) == 1)
check("孤立的是 orphan", unused[0].endswith("orphan.png"))
check("正文引用的不算", not any(x.endswith("used.png") for x in unused))
check("图库引用的不算", not any(x.endswith("gallery.png") for x in unused))

n2 = lib.add_note(t.id, "note")
lib.set_content(n2.id, f"<img src=\"{rel2}\">\n")
lib.save()
check("HTML 里的引用也算", lib.unused_attachments() == [])

lib.set_content(n2.id, "删掉图片\n")
lib.save()
check("保留历史版本仍引用的图片", lib.unused_attachments() == [])
lib.history.drop(n2.id)
unused2 = lib.unused_attachments()
check("历史清除后才成为孤立", len(unused2) == 1)

removed = lib.purge_attachments(unused2)
check("删除返回数量", removed == 1)
left = [p.name for p in lib.attachments_dir.iterdir()]
check("目录只剩 2 个", len(left) == 2)
check("孤立文件没了", not any("orphan" in x for x in left))
check("再查为空", lib.unused_attachments() == [])

names = ["图 (正面).png", "图 2.png", "预览 3.png", "A&B.png", "其他 4.png",
         "内嵌 (图 (1)).png", "x%20y.png", "描述.png"]
image = QImage(8, 8, QImage.Format_RGB32)
image.fill(Qt.red)
for name in names:
    assert image.save(str(lib.attachment_path(name)))
source = "\n\n".join([
    "![图](  attachments/图 (正面).png  )",
    f'![编码](attachments/{quote(names[1])} "标题")',
    "![尖括号](<attachments/预览 3.png>)",
    "![符号](attachments/A&B.png)",
    "<img src='attachments/其他 4.png'>",
    "![嵌套](attachments/内嵌 (图 (1)).png)",
    "![原名](attachments/x%20y.png)",
])
note = lib.add_note(t.id, "note", source)
note.description = "文本 [链接](attachments/描述.png)"
lib.save()
report = lib.audit()
check("复杂文件名、标题与说明不误报", not report["missing_attachments"] and not report["unused_attachments"])
win = MainWindow(lib)
win.editor.set_note(note)
doc = win.editor.preview.document()
loaded = []
for pos in range(doc.characterCount()):
    if doc.characterAt(pos) != "\ufffc":
        continue
    cursor = win.editor.preview.textCursor()
    cursor.setPosition(pos + 1)
    url = QUrl(cursor.charFormat().toImageFormat().name())
    resource = doc.resource(QTextDocument.ImageResource, url)
    loaded.append(resource is not None and not resource.isNull())
check("预览的每张本地图片都能由 Qt 读取", loaded == [True] * 7)

mime = QMimeData()
mime.setImageData(image)
check("原生粘贴菜单可接收纯图片", win.editor.edit.canInsertFromMimeData(mime))
win.editor.edit.moveCursor(win.editor.edit.textCursor().End)
win.editor.edit.insertFromMimeData(mime)
check("粘贴后尚有草稿", win._pending_save is not None)
with patch("timodesk.ui.main_window.confirm") as confirm, patch("timodesk.ui.main_window.info"):
    win.clean_attachments()
    check("清理前先保存当前草稿", win._pending_save is None and not confirm.called
          and "![图片]" in lib.content(note.id) and not lib.unused_attachments())

extra = lib.attachment_path("后来引用.png")
extra.write_bytes(b"new")
unused = lib.unused_attachments()
lib.set_content(n2.id, "![新图](attachments/后来引用.png)")
check("确认后再次检查引用", not lib.purge_attachments(unused) and extra.exists())
different = lib.attachment_path("被替换.png")
different.write_bytes(b"before")


def replace(*args, **kwargs):
    different.write_bytes(b"changed")
    return True


with patch("timodesk.ui.main_window.confirm", side_effect=replace):
    win.clean_attachments()
check("确认期间被替换的附件保留", different.read_bytes() == b"changed")
lib.note_path(n2.id).write_text("![外部](attachments/被替换.png)", encoding="utf-8")
check("窗口外修改正文仍保护新引用", not lib.purge_attachments([different.name]) and different.exists())

undo_image = lib.attachment_path("待撤销.png")
undo_image.write_bytes(b"undo")
undo_note = lib.add_note(t.id, "note", "![图](attachments/待撤销.png)")
with win.undoable("永久删除", note_ids=[undo_note.id]):
    lib.delete_note(undo_note.id, hard=True)
check("撤销快照保护已移除笔记的图片", undo_image.name not in lib.unused_attachments(
    snapshots=win.undo_stack.snapshots()))
broken = lib.history.note_dir(n2.id) / "broken.json"
broken.write_bytes(b"{")
check("历史损坏暂停清理", lib.audit()["incomplete"] and not lib.purge_attachments([different.name]))
broken.unlink()
win.close()

print(f"\ntotal: {ok} / {ok + fail}")
sys.exit(0 if fail == 0 else 1)
