"""Markdown 渲染：把笔记正文转成预览用的 HTML。

外部导出格式只支持「简单 Markdown」，这里按便签的阅读习惯放宽一点：
换行即断行（nl2br），支持标题、粗斜体、列表、待办、引用、代码、表格、图片和链接。
"""
from __future__ import annotations

import html
import re
import threading
from pathlib import Path
from urllib.parse import unquote

import markdown

_MD_EXTENSIONS = ["fenced_code", "tables", "nl2br", "sane_lists"]
_md_lock = threading.Lock()
_md_instance: markdown.Markdown | None = None


class _TableBoundaries(markdown.preprocessors.Preprocessor):
    """代码和 HTML 提取后，给紧贴正文的顶格表格补上段落边界。"""

    def run(self, lines):
        table = self.md.parser.blockprocessors["table"]
        out = []
        divider = -1
        for index, line in enumerate(lines):
            if index == divider:
                out.append(line)
                continue
            has_pipe = "|" in line
            if divider >= 0 and (not has_pipe or LIST_RE.match(line)):
                if line:
                    out.append("")
                divider = -1
            if has_pipe and index + 1 < len(lines):
                separator = lines[index + 1]
                # 表身的 “| - | - |” 常用作空值。连续两张表要求完整分隔线。
                if ("|" in separator and ("---" if divider >= 0 else "-") in separator
                        and not line.startswith((" ", ">")) and not separator.startswith(" ")
                        and not LIST_RE.match(line) and table.test(None, line + "\n" + separator)):
                    if out and out[-1]:
                        out.append("")
                    divider = index + 1
            out.append(line)
        return out


class _TaskLists(markdown.treeprocessors.Treeprocessor):
    """纯待办列表的方框就是项目符号，混合列表和编号仍保留层级。"""

    def run(self, root):
        for group in root.iter():
            if group.tag not in ("ul", "ol"):
                continue
            tasks = 0
            for item in group:
                body = item[0] if len(item) and item[0].tag == "p" else item
                if body.text or not len(body):
                    continue
                link = body[0]
                if link.tag == "a" and link.get("href", "").startswith("todo:") and link.text in ("☐", "☑"):
                    link.set("class", "todo")
                    tasks += 1
            if group.tag == "ul" and tasks == len(group):
                group.set("style", "list-style-type:none")


def _markdown() -> markdown.Markdown:
    """复用一个 Markdown 实例：每次新建都要重新装配扩展，单次约 4ms。"""
    global _md_instance
    if _md_instance is None:
        _md_instance = markdown.Markdown(extensions=_MD_EXTENSIONS, output_format="html5")
        _md_instance.preprocessors.register(_TableBoundaries(_md_instance), "table_boundaries", 15)
        _md_instance.treeprocessors.register(_TaskLists(_md_instance), "task_lists", 15)
    return _md_instance


def warm_up() -> None:
    """后台预热：首次渲染要 import markdown 并加载扩展（约 200ms），提前做掉，点开笔记就不用等。"""
    try:
        with _md_lock:
            _markdown()
    except Exception:  # 预热失败不影响正常渲染
        pass


TASK_RE = re.compile(r"^(\s*(?:[-*+]|\d+\.)\s+)\[([ xX])\]\s+", re.M)
LIST_RE = re.compile(r"^(\s*)([-*+]|\d+\.)\s+")
_FENCE = re.compile(r"^(`{3,}|~{3,})[^`~]*$")
_RAW_CODE = re.compile(r"^ {0,3}<(pre|code)\b[^>]*>", re.I)


def _list_rows(lines: list[str]):
    """识别正文清单和缩进子项，跳过围栏和独立的缩进代码。"""
    fence = None
    html_end = None
    parent_indent = -1
    ordered = False
    for lineno, line in enumerate(lines):
        if fence:
            if line.rstrip() == fence:
                fence = None
            continue
        if html_end:
            if html_end in line.lower():
                html_end = None
            continue
        raw = _RAW_CODE.match(line)
        if raw:
            closing = f"</{raw[1].lower()}>"
            if closing not in line.lower():
                html_end = closing
            parent_indent = -1
            continue
        opening = _FENCE.match(line)
        if opening:
            fence = opening.group(1)
            parent_indent = -1
            continue
        if not line.strip():
            continue
        item = LIST_RE.match(line)
        if not item:
            parent_indent = -1
            continue

        indent = len(item[1].expandtabs(4))
        if indent > parent_indent + 4:
            continue
        numbered = item[2].endswith(".")
        new_list = parent_indent < 0 or (indent <= parent_indent and ordered != numbered)
        yield lineno, new_list, TASK_RE.match(line)
        parent_indent, ordered = indent, numbered


def is_task_line(text: str, line: int) -> bool:
    """点击旧预览时，正文中的待办可能已经被包进代码块。"""
    for number, _, task in _list_rows(text.split("\n")):
        if number >= line:
            return number == line and task is not None
    return False


def _render_tasks(text: str, task_marks: dict[int, int] | None = None) -> str:
    """按原文行号生成待办链接，保留有序列表的编号。"""
    lines = text.split("\n")
    for lineno, new_list, match in _list_rows(lines):
        line = lines[lineno]
        if match:
            if task_marks is not None:
                task_marks[lineno] = match.start(2)
            box = "☑" if match.group(2).lower() == "x" else "☐"
            line = f"{match.group(1)}[{box}](todo:{lineno}) {line[match.end():]}"
        if new_list and lineno and lines[lineno - 1].strip():
            line = "\n" + line
        lines[lineno] = line
    return "\n".join(lines)


def _abs_images(html_text: str, root: Path) -> str:
    """把 attachments/xxx 的相对图片路径换成绝对 file:// URI，保证预览能显示。"""

    def repl(m: re.Match) -> str:
        src = html.unescape(m["src"])
        if re.match(r"^(https?:|file:|data:|qrc:)", src, re.I):
            return m.group(0)
        try:
            path = root / src
            if "%" in src and not path.is_file():
                decoded = unquote(path.name)
                if "/" not in decoded and "\\" not in decoded and decoded not in ("", ".", ".."):
                    path = path.with_name(decoded)
            return f'{m["prefix"]}src="{path.resolve().as_uri()}"'
        except (OSError, ValueError):
            return m.group(0)

    return re.sub(r"""(?P<prefix><img\b[^<>]*?\s)src\s*=\s*(?P<q>['"])(?P<src>[^<>\r\n]+?)(?P=q)""",
                  repl, html_text, flags=re.I)


def _css(colors: dict[str, str], font_size: int) -> str:
    return f"""
body {{ color:{colors['ink']}; font-family:{colors['font_text']}; font-size:{font_size}px;
       line-height:1.85; margin:0; }}
h1 {{ font-size:24px; font-weight:600; margin:22px 0 10px; }}
h2 {{ font-size:19px; font-weight:600; margin:18px 0 8px; }}
h3 {{ font-size:16px; font-weight:600; margin:14px 0 6px; color:{colors['ink_soft']}; }}
p {{ margin: 8px 0; }}
a {{ color:{colors['accent_text']}; text-decoration:underline; }}
a.todo {{ text-decoration:none; }}
li {{ margin:4px 0; }}
blockquote {{ margin:10px 0; padding:6px 14px; border-left:3px solid {colors['card_border_strong']};
             color:{colors['muted']}; background:{colors['paper_alt']}; border-radius:0 8px 8px 0; }}
code {{ background:{colors['card_soft']}; padding:1px 5px; border-radius:4px;
       font-family:"Cascadia Code",Consolas,monospace; font-size:13px; color:{colors['ink_soft']}; }}
pre {{ background:{colors['paper_alt']}; padding:12px 14px; border-radius:8px; border:1px solid {colors['card_border']}; }}
pre code {{ background:transparent; padding:0; }}
ul, ol {{ margin:8px 0; padding-left:24px; }}
hr {{ border:none; border-top:1px solid {colors['card_border']}; margin:18px 0; }}
img {{ max-width:100%; border-radius:8px; margin:6px 0; }}
table {{ border-collapse:collapse; margin:10px 0; }}
th, td {{ border:1px solid {colors['card_border']}; padding:6px 10px; }}
th {{ background:{colors['card_soft']}; font-weight:600; }}
.empty {{ color:{colors['faint']}; }}
"""


def render(text: str, root: str | Path, empty_hint: str = "开始写点什么……", *,
           for_print: bool = False, task_marks: dict[int, int] | None = None) -> str:
    from .ui.theme import C, LIGHT, READING_SIZE

    css = _css(LIGHT if for_print else C, 15 if for_print else READING_SIZE)
    if task_marks is not None:
        task_marks.clear()
    body = text or ""
    if not body.strip():
        return f'<html><head><style>{css}</style></head><body><p class="empty">{html.escape(empty_hint)}</p></body></html>'
    body = _render_tasks(body, task_marks)
    with _md_lock:
        parser = _markdown()
        try:
            inner = parser.convert(body)
        finally:
            # 复用扩展，但每篇的引用定义和临时 HTML 都止于本次转换。
            parser.reset()
    inner = _abs_images(inner, Path(root))
    return f"<html><head><meta charset='utf-8'><style>{css}</style></head><body>{inner}</body></html>"
