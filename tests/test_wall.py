"""图片墙：拖入文件、Ctrl+V 粘贴、Delete 删除。"""
import os
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, ".")
from PyQt5.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt5.QtGui import QColor, QDragEnterEvent, QDragMoveEvent, QDropEvent, QImage, QPainter, QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from timodesk.render import render
from timodesk.store import Library
from timodesk.ui.editor import ImageWall
from timodesk.ui.theme import apply_theme
from timodesk.ui.widgets import NoteCardDelegate

app = QApplication(sys.argv)
apply_theme(app, "light")

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


shutil.rmtree("worklib_wall", ignore_errors=True)
base = Path("worklib_wall")
lib = Library(str(base)).load()
t = lib.add_topic("图")
g = lib.add_note(t.id, "gallery")
lib.save()

# 造两张图
srcs = []
for i, color in enumerate([(230, 120, 120), (120, 160, 230)]):
    p = Path(f"_tmp_wall_{i}.png")
    img = QImage(80 + i * 20, 60, QImage.Format_RGB32)
    img.fill(QColor(*color))
    img.save(str(p))
    srcs.append(str(p))

from timodesk.ui.editor import NoteEditor

ed = NoteEditor(lib)
ed.resize(900, 700)
ed.show()
ed.set_note(g)
app.processEvents()

check("墙是 ImageWall", isinstance(ed.wall, ImageWall))
check("初始没有图片", len(g.images) == 0)

# 从视口发送完整拖放，避免只测试后端导入方法而漏掉视口禁用的问题。
mime = QMimeData()
mime.setUrls([QUrl.fromLocalFile(str(Path(src).absolute())) for src in srcs])
actions = (Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
events = (QDragEnterEvent(QPoint(30, 35), *actions), QDragMoveEvent(QPoint(30, 35), *actions),
          QDropEvent(QPointF(30, 35), *actions))
for event in events:
    QApplication.sendEvent(ed.wall.viewport(), event)
check("图片墙的视口接收文件并明确复制", all(event.isAccepted() and event.dropAction() == Qt.CopyAction
                                    for event in events))
app.processEvents()
check("拖入后两张", len(g.images) == 2)
check("墙显示两张", ed.wall.count() == 2)
check("顺序与拖入一致", len(g.images) == 2)

# 粘贴
img = QImage(100, 100, QImage.Format_RGB32)
img.fill(QColor(80, 80, 80))
app.clipboard().setImage(img)
ed._paste_wall_image()
app.processEvents()
check("粘贴后三张", len(g.images) == 3)
check("粘贴的图存在", lib.attachment_abspath(g.images[-1]).exists())

# 删除第一张
ed.wall.item(0).setSelected(True)
first = g.images[0]
ed._remove_selected_images()
app.processEvents()
check("删除后剩两张", len(g.images) == 2)
check("删的是第一张", first not in g.images)
check("墙上也少一张", ed.wall.count() == 2)

# 重载后仍在
lib2 = Library(str(base)).load()
check("重载仍是两张", len(lib2.notes[g.id].images) == 2)

cached = ed.wall.item(0).icon().cacheKey()
ed.set_note(g)
check("重复打开图库复用缩略图", cached == ed.wall.item(0).icon().cacheKey())
attachment = lib.attachment_abspath(g.images[0])
older = attachment.stat().st_mtime_ns
replacement = QImage(100, 80, QImage.Format_RGB32)
replacement.fill(QColor("#145AAA"))
assert replacement.save(str(attachment), "PNG")
os.utime(attachment, ns=(older, older + 2_000_000_000))
ed.set_note(g)
updated = ed.wall.item(0).icon()
check("图片被覆盖后读取新版", updated.pixmap(200, 200).toImage().pixelColor(100, 100).name() == "#145aaa")
attachment.write_bytes(b"not an image")
ed.set_note(g)
check("损坏图片显示可理解的状态", ed.wall.item(0).text() == "无法读取图片")

delegate = NoteCardDelegate(lib)
check("坏图不显示封面", delegate._cover(g) is None)
cover_source = QImage(400, 300, QImage.Format_RGB32)
cover_source.fill(QColor("#0000aa"))
paint = QPainter(cover_source)
paint.fillRect(0, 0, 133, 300, QColor("#aa0000"))
paint.fillRect(267, 0, 133, 300, QColor("#00aa00"))
paint.end()
assert cover_source.save(str(attachment), "PNG")
delegate.refresh_covers()
cover = delegate._cover(g)
image = cover.toImage()
check("封面保留居中方形画幅", [image.pixelColor(x, 59).name() for x in (23, 59, 94)]
      == ["#aa0000", "#0000aa", "#00aa00"])
delegate.refresh_covers()
check("刷新列表后复用未改变的封面", delegate._cover(g).cacheKey() == cover.cacheKey())
attachment.unlink()
delegate.refresh_covers()
check("刷新列表后移除已丢失的封面", delegate._cover(g) is None)

# 空剪贴板
app.clipboard().clear()
before = len(g.images)
ed._paste_wall_image()
app.processEvents()
check("空剪贴板不增图", len(g.images) == before)


# 批量导入只提交一次，出错时恢复图库、磁盘与原文件。
prior = list(g.images)
old_files = set(lib.attachments_dir.iterdir())
with patch.object(lib, "save", side_effect=OSError("busy")):
    ed._add_images_from_files(srcs)
    check("索引失败保留旧图库和附件集", prior == g.images and old_files == set(lib.attachments_dir.iterdir()))
    ed.wall.setCurrentRow(0)
    ed._remove_selected_images()
    check("移除失败时恢复原顺序", prior == g.images and ed.wall.count() == len(prior))
ed._add_images_from_files([srcs[0], "missing.png"])
check("批量复制失败回滚已导入的副本", prior == g.images and old_files == set(lib.attachments_dir.iterdir()))
with patch.object(lib, "save", wraps=lib.save) as save:
    ed._add_images_from_files(srcs)
    check("批量导入只写一次索引", save.call_count == 1 and len(g.images) == len(prior) + 2)

lib.delete_note(g.id)
ed._flash("上一条提示", 10)
ed.set_note(g)
ed.wall.setCurrentRow(0)
old_images = list(g.images)
QTest.keyClick(ed.wall, Qt.Key_Delete)
QTest.keyClick(ed.wall, Qt.Key_Backspace)
ed._add_images_from_files(srcs)
ed._paste_wall_image()
QTest.qWait(40)
check("回收站的图库保留原图和顺序", old_images == g.images and Library(base).load().notes[g.id].images == old_images)
check("回收站的图库禁止拖动、置顶与标色", not ed.wall.dragEnabled() and not ed.wall.viewport().acceptDrops()
      and not ed.btn_pin.isEnabled() and not ed.btn_color.isEnabled())
check("旧操作提示不清空只读状态", "只读" in ed.save_state.text() and not ed.feedback.text())
ed._flash("临时反馈", 10)
QTest.qWait(40)
check("临时反馈到期不清空只读状态", "只读" in ed.save_state.text() and not ed.feedback.text())
lib.restore_note(g.id)
ed.set_note(g)
check("恢复后能再次拖动和操作", ed.wall.dragEnabled() and ed.wall.viewport().acceptDrops() and ed.btn_pin.isEnabled())

copied = QMimeData()
copied.setUrls(mime.urls())
app.clipboard().setMimeData(copied)
before = len(g.images)
QTest.keyClick(ed.wall, Qt.Key_V, Qt.ControlModifier)
check("图片墙粘贴多个原文件", len(g.images) == before + 2 and all(
    lib.attachment_abspath(rel).read_bytes() == Path(src).read_bytes()
    for rel, src in zip(g.images[-2:], srcs)))

# 正文拖入点与原来选中的文字位于两个不同的段落。
body = "开头\n正文段落\n保留选区"
ed.set_note(lib.add_note(t.id, "note", body))
app.processEvents()
editor = ed.edit
cursor = editor.textCursor()
cursor.setPosition(body.index("段落"))
point = editor.cursorRect(cursor).center()
cursor.setPosition(body.index("保留"))
cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
editor.setTextCursor(cursor)
for event in (QDragEnterEvent(point, *actions), QDragMoveEvent(point, *actions), QDropEvent(QPointF(point), *actions)):
    QApplication.sendEvent(editor.viewport(), event)
inserted = editor.toPlainText()
check("按落点插图并保留原选区文字", inserted.startswith("开头\n正文\n![图片]") and inserted.count("![图片]") == 2
      and inserted.endswith("\n段落\n保留选区") and event.dropAction() == Qt.CopyAction)
editor.undo()
check("一次撤销整批图片", editor.toPlainText() == body)
move = QDragEnterEvent(point, Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
QApplication.sendEvent(editor.viewport(), move)
check("外部图片仅允许复制", not move.isAccepted())
QTest.keyClick(editor, Qt.Key_V, Qt.ControlModifier)
check("复制本地图片后粘贴在正文中", editor.toPlainText().count("![图片]") == 2)
app.clipboard().clear()

for p in srcs:
    Path(p).unlink(missing_ok=True)
for p in base.glob("attachments/*"):
    p.unlink(missing_ok=True)

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
