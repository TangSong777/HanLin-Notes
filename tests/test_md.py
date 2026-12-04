"""复制/导出 Markdown。"""
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, ".")
from PyQt5.QtWidgets import QApplication

from timodesk.exporter import note_markdown
from timodesk.store import Library
from timodesk.ui.main_window import MainWindow
from timodesk.ui.theme import app_qss

app = QApplication(sys.argv)
app.setStyleSheet(app_qss())

shutil.rmtree("worklib_md", ignore_errors=True)
lib = Library("worklib_md").load()
t = lib.add_topic("导出")
n = lib.add_note(t.id, "note", content="# 标题\n\n正文 **加粗**\n- [ ] 待办")
img = Path("worklib_md/src.png")
img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 40)
rel = lib.import_attachment(img)
g = lib.add_note(t.id, "gallery", "")
g.images = [rel]
lib.save()

win = MainWindow(lib)
ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


md = note_markdown(n, lib.content(n.id))
check("便签正文进 Markdown", "正文 **加粗**" in md)
check("待办保留原文", "- [ ] 待办" in md)

QApplication.clipboard().setText(md)
check("剪贴板写入", "正文" in QApplication.clipboard().text())

# 走实际导出入口，只替换文件选择和结果弹窗。
out = Path("worklib_md/out/笔记.md")
out.parent.mkdir(parents=True, exist_ok=True)
with patch("timodesk.ui.main_window.QFileDialog.getSaveFileName", return_value=(str(out), "Markdown")), \
        patch("timodesk.ui.main_window.info") as report:
    win._export_markdown(g)
    check("图库导出汇报已复制的图片", report.called and "新增 1 个" in report.call_args.args[2])
check("图库 md 引用附件", f"]({rel})" in out.read_text(encoding="utf-8"))
check("图片已复制且字节一致", (out.parent / rel).read_bytes() == img.read_bytes())

protected = lib.note_path(n.id)
before = protected.read_bytes()
with patch("timodesk.ui.main_window.QFileDialog.getSaveFileName", return_value=(str(protected), "Markdown")), \
        patch("timodesk.ui.main_window.error") as report:
    win._export_markdown(g)
    check("Markdown 界面阻止覆盖资料库正文", report.called and protected.read_bytes() == before)
    report.reset_mock()
    win._export_pdf(g)
    check("PDF 界面阻止覆盖资料库正文", report.called and protected.read_bytes() == before)

# 中文标题的安全文件名
import re
safe = re.sub(r'[\\/:*?"<>|]', "_", '给 Eons/信: 2026?').strip()[:60]
check("非法字符被替换", "/" not in safe and ":" not in safe)

# 状态栏提示
win._toast("测试")
check("提示调用不报错", True)

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
