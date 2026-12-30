"""预览里的待办方框点击后要能回写正文。"""
import io, os, shutil, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from unittest.mock import patch

from PyQt5.QtCore import QUrl
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QApplication
from timodesk.render import _markdown, render
from timodesk.store import Library
from timodesk.ui.main_window import MainWindow

ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("PASS", name)
    else:
        fail += 1
        print("FAIL", name, extra)


def check_render(root):
    render("上篇\n\n[ref]: https://example.invalid/prior", root)
    check("不同笔记的引用定义隔离", "example.invalid" not in render("[链接][ref]", root))
    render("[链接][ref]\n\n[ref]: https://example.invalid/current", root, for_print=True)
    check("导出后引用清空", "example.invalid" not in render("[链接][ref]", root))
    for _ in range(12):
        render("<b>正文</b>\n\n~~~\n示例\n~~~", root)
    check("多次渲染没有堆积临时 HTML", not _markdown().htmlStash.rawHtmlBlocks)
    parser = _markdown()
    with patch.object(parser, "convert", side_effect=ValueError("模拟错误")):
        parser.references["ref"] = ("https://example.invalid/error", "")
        try:
            render("错误示例", root)
        except ValueError:
            pass
    check("异常后引用清空", "example.invalid" not in render("[链接][ref]", root))

    marks = {}
    for example in ("~~~md\n- [ ] 示例\n~~~", "```md\n- [ ] 示例\n```",
                    "    - [ ] 示例", "<pre><code>\n- [ ] 示例\n</code></pre>"):
        text = example + "\n\n- [ ] 实际任务"
        html = render(text, root, task_marks=marks)
        check("代码内只显示原文 " + example.splitlines()[0],
              "- [ ] 示例" in html and html.count("todo:") == 1
              and marks == {text.count("\n"): 3})
    html = render("普通段落\n- [x] 完成\n\n    - [ ] 子项\n- [ ] 其他", root)
    check("嵌套待办只用方框标记", html.count('list-style-type:none') == 2 and html.count("todo:") == 3)
    html = render("1. [x] 已做\n2. [ ] 继续\n- 普通\n- [ ] 混合", root)
    check("保留编号与普通项目符号", "<ol>" in html and "<ul>" in html and html.count("todo:") == 3)

    grid = "|姓名|进度|\n|:---|---:|\n|甲|25%|"
    html = render("前言\n" + grid + "\n下文", root)
    check("正文紧贴表格前后", "<p>前言</p>" in html and html.count("<tr>") == 2 and "<p>下文</p>" in html)
    html = render("- [ ] 前项\n" + grid + "\n- [ ] 后项", root)
    check("待办之间的表格保留原始行号", html.count("<ul ") == 2 and "<table>" in html and "todo:4" in html)
    html = render(grid + "\n| - | - |\n" + grid, root, for_print=True)
    check("连续两张表和空值行", html.count("<table>") == 2 and html.count("<tr>") == 5)
    html = render("~~~\n" + grid + "\n~~~\n\n    " + grid.replace("\n", "\n    "), root)
    check("代码里的表格保留原文", "<table>" not in html and html.count("|姓名|进度|") == 2)
    html = render("说明\n甲|乙\n---|---\n`a|b`|a\\|b\n尾段", root)
    check("保留单元格里的代码和转义竖线", "<code>a|b</code>" in html and "<td>a|b</td>" in html and "<p>尾段</p>" in html)


def check_pending_clicks(editor):
    text = editor.edit
    def reset(body):
        text.setPlainText(body)
        editor._refresh_preview()

    def click(line):
        editor.preview.anchorClicked.emit(QUrl(f"todo:{line}"))

    original = "- [ ] 同名\n- [ ] 同名"
    reset(original)
    text.textCursor().insertText("新增😀\n")
    click(1)
    check("预览未刷新时跟随同名原项", text.toPlainText() == "新增😀\n- [ ] 同名\n- [x] 同名")
    text.undo()
    check("撤销只还原方框", text.toPlainText() == "新增😀\n" + original)
    text.redo()
    check("重做只勾选原项", text.toPlainText().endswith("- [x] 同名"))

    for replacement in ("", "- [ ] 替换\n"):
        reset(original)
        cursor = text.textCursor()
        cursor.setPosition(text.document().findBlockByNumber(1).position(), QTextCursor.KeepAnchor)
        cursor.insertText(replacement)
        click(0)
        check("删除或替换整行后忽略旧方框 " + replacement.strip(), text.toPlainText() == replacement + "- [ ] 同名")
    for prefix in ("~~~\n", "    "):
        reset(original)
        text.textCursor().insertText(prefix)
        click(0)
        check("改成代码后禁止旧预览回写", text.toPlainText() == prefix + original)
    reset(original)
    text.setReadOnly(True)
    click(0)
    check("只读正文不能被预览修改", text.toPlainText() == original)
    text.setReadOnly(False)
    other = editor.lib.add_note(editor.note.topic_id, "note", content="- [ ] 另一篇")
    editor.set_note(other, defer_preview=True)
    click(0)
    check("切换后旧预览不能勾到另一篇", text.toPlainText() == "- [ ] 另一篇")


def main():
    app = QApplication(sys.argv)
    root = tempfile.mkdtemp(prefix="timo-todo-")
    try:
        lib = Library(root)
        lib.load()
        t = lib.add_topic("杂事")
        n = lib.add_note(t.id, "note", content="- [ ] 买牛奶\n- [x] 喂猫\n\n普通段落")
        lib.save()
        w = MainWindow(lib)
        w.resize(1280, 830)
        w.show()
        w.editor.set_note(lib.notes[n.id])
        app.processEvents()

        body = w.editor.edit.toPlainText()
        check("初始正文", "[ ] 买牛奶" in body and "[x] 喂猫" in body, body)

        w.editor._toggle_todo(0)
        app.processEvents()
        body = w.editor.edit.toPlainText()
        check("第一行已勾选", body.split("\n")[0] == "- [x] 买牛奶", body.split("\n")[0])

        w.editor._toggle_todo(1)
        app.processEvents()
        body = w.editor.edit.toPlainText()
        check("第二行取消勾选", body.split("\n")[1] == "- [ ] 喂猫", body.split("\n")[1])

        # 点击回写后要能存进文件
        w.save_now()
        app.processEvents()
        saved = io.open(os.path.join(root, "notes", n.id + ".md"), encoding="utf-8").read()
        check("已写入文件", "- [x] 买牛奶" in saved and "- [ ] 喂猫" in saved, saved[:60])

        # 模拟预览里点方框（信号通路）
        w.editor._toggle_todo(1)
        app.processEvents()
        w.editor.preview.anchorClicked.emit(QUrl("todo:1"))
        app.processEvents()
        check("点方框回调生效", w.editor.edit.toPlainText().split("\n")[1] == "- [ ] 喂猫", w.editor.edit.toPlainText().split("\n")[1])

        # 预览 HTML 里方框是链接
        html = w.editor.preview.toHtml()
        check("预览里有 todo 链接", "todo:" in html or "☐" in html, html[:80])

        w.editor.edit.setPlainText("😀 测试 1️⃣\n- [ ] 第二行\n第三行")
        w.editor._toggle_todo(1)
        check("表情后面的待办只修改方框", w.editor.edit.toPlainText() == "😀 测试 1️⃣\n- [x] 第二行\n第三行")
        w.editor.edit.moveCursor(w.editor.edit.textCursor().End)
        w.editor._prefix("## ")
        check("表情后面的标题插到行首", w.editor.edit.toPlainText().endswith("\n## 第三行"))
        w.editor.edit.undo()
        check("可单独撤销标题", w.editor.edit.toPlainText().endswith("- [x] 第二行\n第三行"))

        check_render(root)
        check_pending_clicks(w.editor)
        w.close()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"\ntotal: {ok} / {ok + fail}")
    return 0 if fail == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
