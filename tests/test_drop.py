"""拖拽：只接受 .md / .markdown / .txt；笔记包与文件夹不再被接受。"""
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, ".")
from PyQt5.QtCore import QMimeData, QPoint, QUrl, Qt
from PyQt5.QtGui import QDragEnterEvent, QDropEvent
from PyQt5.QtWidgets import QApplication

from timodesk.exporter import export_zip
from timodesk.store import Library
from timodesk.ui.main_window import MainWindow
from timodesk.ui.theme import app_qss

app = QApplication(sys.argv)
app.setStyleSheet(app_qss())

for d in ("worklib_drop_src", "worklib_drop"):
    shutil.rmtree(d, ignore_errors=True)

src = Library("worklib_drop_src").load()
t = src.add_topic("拖拽")
src.add_note(t.id, "note", content="x")
src.save()
zip_path, _ = export_zip(src, "worklib_drop_src/out.zip")

lib = Library("worklib_drop").load()
win = MainWindow(lib)
win.show()

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


def mime_for(path):
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(path))])
    return md


# 1. 可拖拽判定
check("zip 不再可拖", not win._droppable(str(zip_path)))
check("目录不再可拖", not win._droppable("worklib_drop_src"))
check("md 可拖", win._droppable("README.md"))

# 2. dragEnter 拒绝 zip
md1 = mime_for(zip_path)
ev = QDragEnterEvent(QPoint(40, 40), Qt.CopyAction, md1, Qt.LeftButton, Qt.NoModifier)
QApplication.sendEvent(win, ev)
check("zip 被拒绝", not ev.isAccepted())

# 3. 准备一个真正要拖入的 markdown
tmp = Path("worklib_drop/拖进来的笔记.md")
tmp.parent.mkdir(parents=True, exist_ok=True)
tmp.write_text("# 拖进来的标题\n\n正文内容", encoding="utf-8")

md2 = mime_for(tmp)
ev2 = QDragEnterEvent(QPoint(40, 40), Qt.CopyAction, md2, Qt.LeftButton, Qt.NoModifier)
QApplication.sendEvent(win, ev2)
check("md 被接受", ev2.isAccepted())

# 4. drop 后变成一条文章
md3 = mime_for(tmp)
ev3 = QDropEvent(QPoint(40, 40), Qt.CopyAction, md3, Qt.LeftButton, Qt.NoModifier)
QApplication.sendEvent(win, ev3)
QApplication.processEvents()

check("drop 后新增 1 条", len(lib.notes) == 1)
n = next(iter(lib.notes.values())) if lib.notes else None
check("首行成了标题", bool(n) and n.type == "article" and n.title == "拖进来的标题")
check("正文不含标题行", bool(n) and lib.content(n.id).strip() == "正文内容")

win.undo()
check("撤销首次导入同步撤销新主题", not lib.notes and not lib.topics)
win.redo()
check("重做首次导入恢复主题和正文", n.id in lib.notes and n.topic_id in lib.topics)

# 同批文件保留格式和拖入顺序，资源管理器即使建议移动也只收到复制结果。
demo = tmp.with_name("代码.md")
demo.write_bytes("# 代码\r\n\r\n    code  \r\n".encode("utf-8-sig"))
second = tmp.with_name("另一篇.txt")
second.write_bytes("另一篇正文".encode("utf-16"))
batch = QMimeData()
batch.setUrls([QUrl.fromLocalFile(str(p.absolute())) for p in (demo, second, demo, tmp)])
operations = Qt.CopyAction | Qt.MoveAction
enter = QDragEnterEvent(QPoint(40, 40), operations, batch, Qt.LeftButton, Qt.ShiftModifier)
QApplication.sendEvent(win, enter)
drop = QDropEvent(QPoint(40, 40), operations, batch, Qt.LeftButton, Qt.ShiftModifier)
with patch.object(lib, "save", wraps=lib.save) as save:
    QApplication.sendEvent(win, drop)
check("拖入强制复制且只写一次索引", enter.dropAction() == drop.dropAction() == Qt.CopyAction
      and drop.isAccepted() and save.call_count == 1)
pair = list(lib.notes)[1:]
check("批量去重并保留缩进和尾随空格", len(pair) == 2 and lib.content(pair[0]) == "    code  \n"
      and lib.content(pair[1]) == "另一篇正文")
win.undo()
check("整批一次撤销", list(lib.notes) == [n.id])
win.redo()
check("重做恢复原顺序", list(Library(lib.root).load().notes) == [n.id, *pair])
move = QDragEnterEvent(QPoint(40, 40), Qt.MoveAction, batch, Qt.LeftButton, Qt.ShiftModifier)
QApplication.sendEvent(win, move)
check("拒绝仅允许移动的拖入", not move.isAccepted())

before = set(lib.notes_dir.iterdir()), list(lib.notes), lib.json_path.read_bytes(), win.undo_stack.depth()
with patch.object(lib, "save", side_effect=OSError("index busy")):
    win.new_note()
    win._duplicate_note(lib.notes[n.id])
    demo.write_bytes(b"changed text")
    second.write_bytes(b"second change")
    win._import_text_files([demo, second])
check("新建、复制和批量导入失败时副作用一并回滚",
      before == (set(lib.notes_dir.iterdir()), list(lib.notes), lib.json_path.read_bytes(), win.undo_stack.depth()))

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
