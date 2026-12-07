"""拖拽：只接受 .md / .markdown / .txt；笔记包与文件夹不再被接受。"""
import shutil
import sys
from pathlib import Path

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

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
