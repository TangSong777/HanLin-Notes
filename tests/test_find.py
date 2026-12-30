"""编辑器查找条与格式快捷键。"""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, ".")
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from timodesk.store import Library
from timodesk.ui.editor import NoteEditor
from timodesk.ui.theme import app_qss

app = QApplication(sys.argv)
app.setStyleSheet(app_qss())
import shutil

root = Path("worklib_find")
shutil.rmtree(root, ignore_errors=True)
lib = Library(root).load()
t = lib.add_topic("查找")
text = "# 标题\n\n这是第一行 alpha 内容。\n第二行 beta 内容，alpha 又出现一次。\n第三行。\n"
n = lib.add_note(t.id, "article", content=text, title="查找测试")
lib.save()

ed = NoteEditor(lib)
ed.show()
ed.set_note(lib.notes[n.id])

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


ed.hide_find()
# 1. 默认隐藏
check("查找条默认隐藏", not ed.find_bar.isVisible())

# 2. 打开
ed.show_find()
app.processEvents()
check("打开后可见", ed.find_bar.isVisible())

# 3. 搜索词计数
ed.find_edit.setText("alpha")
app.processEvents()
check("计数显示 2 处", ed.find_count.text() == "2 处")
check("已选中第一处", "alpha" in ed.edit.textCursor().selectedText())

# 4. 下一个
ed._find_step(forward=True)
app.processEvents()
check("下一处仍选中 alpha", "alpha" in ed.edit.textCursor().selectedText())
cached_revision = ed._search.revision
cached_text = ed._search.text
ed._find_step(forward=False)
check("方向键复用查找正文快照", ed._search.revision == cached_revision and ed._search.text is cached_text)
ed.edit.appendPlainText(" alpha")
ed._find_step(forward=True)
check("正文变化后查找缓存失效", ed._search.revision != cached_revision and ed.find_count.text() == "3 处")

# 5. 无匹配
ed.find_edit.setText("不存在的词xyz")
app.processEvents()
check("无匹配提示", ed.find_count.text() == "无匹配")

# 6. Esc 关闭
ed.find_edit.setText("alpha")
QTest.keyClick(ed.find_edit, Qt.Key_Escape)
app.processEvents()
check("Esc 关闭查找条", not ed.find_bar.isVisible())

# 7. Ctrl+B 加粗
ed.edit.setPlainText("你好世界")
ed.edit.selectAll()
ed.edit.setFocus()
QTest.keyClick(ed.edit, Qt.Key_B, Qt.ControlModifier)
app.processEvents()
check("Ctrl+B 包裹粗体", ed.edit.toPlainText() == "**你好世界**")

# 8. Ctrl+Shift+T 待办
ed.edit.setPlainText("买菜")
ed.edit.moveCursor(ed.edit.textCursor().Start)
ed.edit.setFocus()
QTest.keyClick(ed.edit, Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
app.processEvents()
check("Ctrl+Shift+T 加待办", ed.edit.toPlainText().startswith("- [ ] "))

ed.edit.setPlainText("\n\n".join(f"### 段落 {number}" for number in range(160)))
ed.set_mode("preview")
app.processEvents()
scroll = ed.preview.verticalScrollBar()
scroll.setValue(scroll.maximum() // 2)
start = scroll.value()
ed.set_mode("split")
ed.set_mode("preview")
app.processEvents()
check("切换预览保留长文滚动位置", start > 0 and scroll.value() == start)

ed.set_mode("split")
ed.edit.appendPlainText("延迟更新测试")
ed.set_mode("edit")
check("隐藏预览时取消待处理的重绘", not ed._preview_timer.isActive())
ed.set_mode("preview")
check("返回预览时显示最新正文", "延迟更新测试" in ed.preview.toPlainText())

ed.set_mode("edit")
other = lib.add_note(t.id, "note", content="第二篇内容")
with patch.object(ed, "_refresh_preview", wraps=ed._refresh_preview) as render:
    ed.set_note(other)
    ed.edit.appendPlainText("继续编辑")
    check("编辑模式换文档不排版隐藏的预览", render.call_count == 0)
    ed.set_mode("split")
    check("切回分屏只排版最新文档一次", render.call_count == 1
          and "继续编辑" in ed.preview.toPlainText() and "延迟更新测试" not in ed.preview.toPlainText())

# 文内计数、前后导航和焦点使用同一份命中结果。
ed.set_mode("edit")
ed.edit.setPlainText("🙂Alpha\nALPHA αβ\n📎alpha A+B A+B")
ed.edit.moveCursor(ed.edit.textCursor().Start)
ed.show_find()
ed.find_edit.setText("aLpHa")
check("忽略大小写并对齐 Emoji 后的光标", ed.find_count.text() == "3 处"
      and ed.edit.textCursor().selectedText() == "Alpha" and ed.edit.textCursor().selectionStart() == 2)
QTest.keyClick(ed.find_edit, Qt.Key_Return, Qt.ShiftModifier)
check("Shift+回车向前回绕", ed.edit.textCursor().selectedText() == "alpha")
QTest.keyClick(ed.find_edit, Qt.Key_Enter)
check("小键盘回车向后回绕", ed.edit.textCursor().selectedText() == "Alpha")
QTest.keyClick(ed.find_edit, Qt.Key_F3)
check("F3 定位下一处", ed.edit.textCursor().selectedText() == "ALPHA")
QTest.keyClick(ed.find_edit, Qt.Key_F3, Qt.ShiftModifier)
check("Shift+F3 定位上一处", ed.edit.textCursor().selectedText() == "Alpha")
ed.find_edit.setText("a+b")
check("按字面内容匹配", ed.find_count.text() == "2 处" and ed.edit.textCursor().selectedText() == "A+B")
ed.edit.moveCursor(ed.edit.textCursor().End)
ed.edit.insertPlainText(" a+b")
check("编辑后立即刷新计数并保留输入位置", ed.find_count.text() == "3 处" and ed.edit.textCursor().atEnd()
      and not ed.edit.textCursor().hasSelection())
ed.find_edit.setText("📎a")
check("搜索词含非 BMP 字符", ed.edit.textCursor().selectedText() == "📎a")
ed.find_edit.setText("没有命中")
check("未命中清理旧选区并禁用导航", not ed.edit.textCursor().hasSelection()
      and not ed.find_previous.isEnabled() and not ed.find_next.isEnabled())
ed.find_edit.clear()
QTest.keyClick(ed.find_edit, Qt.Key_Escape)
ed.edit.selectAll()
ed.show_find()
check("跨段落选区不带入单行查找框", not ed.find_edit.text())
ed.hide_find()

ed.edit.setPlainText("🙂aaaaa\nAa\n😄aaaa")
ed.show_find()
ed.find_edit.setText("aa")
snapshot = ed._search.text
ed.edit.moveCursor(ed.edit.textCursor().End)
ed.edit.insertPlainText("A")
ed.edit.insertPlainText("a")
check("同一段连续输入按不重叠匹配计数", ed.find_count.text() == "6 处" and ed._search.text is snapshot)
ed.edit.moveCursor(ed.edit.textCursor().Start)
ed.edit.insertPlainText("😄Aa\n")
check("文首插入含表情的新段落后即时计数", ed.find_count.text() == "7 处")
ed.edit.undo()
check("跨段撤销后计数", ed.find_count.text() == "6 处")
ed._find_step(restart=True)
check("修改后重新定位跳过表情", ed.edit.textCursor().selectionStart() == 2
      and ed.edit.textCursor().selectedText() == "aa")
ed.edit.setPlainText("a\na")
ed.edit.moveCursor(ed.edit.textCursor().Start)
ed.edit.moveCursor(ed.edit.textCursor().EndOfBlock)
ed.edit.textCursor().deleteChar()
check("删除换行产生新匹配", ed.find_count.text() == "1 处")
ed.edit.undo()
check("恢复换行拆开匹配", ed.find_count.text() == "无匹配")
ed.hide_find()

ed.edit.setPlainText("**标题**\n\n正文含有 **记号**。")
ed.set_mode("split")
ed.preview.setFocus()
app.processEvents()
ed.show_find()
ed.find_edit.setText("**")
check("分屏从预览查找时忽略 Markdown 标记", ed.find_count.text() == "无匹配")
ed.find_edit.setText("记号")
check("预览中命中显示文字", ed.preview.textCursor().selectedText() == "记号")
QTest.keyClick(ed.find_edit, Qt.Key_Escape)
check("Esc 回到预览并释放缓存", ed.preview.hasFocus() and not ed._search.text)
ed.edit.setFocus()
ed.show_find()
ed.find_edit.setText("**")
check("分屏从编辑器查找源码", ed.find_count.text() == "4 处")
ed.preview.setFocus()
ed.show_find()
ed.find_edit.setText("记号")
check("切换查找目标时只高亮当前栏", not ed.edit.textCursor().hasSelection()
      and ed.preview.textCursor().selectedText() == "记号")
ed.preview.selectAll()
ed.find_edit.clear()
check("清空查询保留用户主动选择的内容", ed.preview.textCursor().hasSelection())
ed.edit.setFocus()
ed.show_find()
ed.find_edit.setText("**")
ed.set_mode("preview")
check("切换阅读模式跟随可见内容", ed.find_bar.isVisible() and ed.find_count.text() == "无匹配")
ed.set_mode("edit")
check("切回编辑模式恢复命中", ed.find_count.text() == "4 处")
ed.set_note(n)
check("新笔记清理查找状态", ed.find_bar.isHidden() and not ed.find_edit.text()
      and not ed.find_count.text() and not ed._search.text)

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
