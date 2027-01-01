"""笔记编辑器：便签式正文 + 类型专属视图 + Markdown 预览。

不同笔记类型本来就有各自的呈现方式，这里按类型分开：
* note / article —— Markdown 正文 + 预览
* gallery       —— 图片墙（点击看大图）+ 说明
* account       —— 账号卡片（账号 / 密码 / 备注，可复制）
* link          —— 链接卡片 + 说明
* date          —— 日子卡片（大号日期）+ 说明
"""
from __future__ import annotations

import html
import shutil
import tempfile
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

from PyQt5.QtCore import (
    QEvent,
    QPersistentModelIndex,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QColor,
    QDesktopServices,
    QImage,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QTextCharFormat,
    QTextCursor,
)
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QShortcut,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..render import TASK_RE, is_task_line, render
from ..store import date_countdown, TYPE_LABELS, Library, Note
from ..secrets import SecretError, current_vault
from ..vault import VaultError
from .dialogs import VaultDialog, confirm
from .document_search import DocumentSearch
from .dialogs import error as dlg_error
from .theme import C, ChoiceBox, NOTE_COLORS, color_icon, reading_font, reading_size
from .thumbnails import file_revision, rounded_thumbnail
from .motion import FAST, SmoothWheel, fade_in
from .visuals import glyph
from .widgets import AutoFadeScrollBar, ContextList, human_time


IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")


def _image_paths(source) -> list[str]:
    if not source or not source.hasUrls():
        return []
    paths = (url.toLocalFile() for url in source.urls() if url.isLocalFile())
    return [path for path in paths if Path(path).suffix.lower() in IMAGE_EXTS]


class ImageWall(ContextList):
    """图片墙：可以拖入图片文件、Ctrl+V 粘贴、Delete 删除选中项。"""

    filesDropped = pyqtSignal(list)
    pasteRequested = pyqtSignal()
    deleteRequested = pyqtSignal()
    orderChanged = pyqtSignal()

    def __init__(self, parent=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.setAcceptDrops(True)
        self.setDragDropMode(QListWidget.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self._drag_row = -1

    def startDrag(self, actions):  # noqa: N802
        self._drag_row = self.currentRow()
        super().startDrag(actions)

    def _is_self_drag(self, e) -> bool:
        return e.source() is self and self._drag_row >= 0

    def _accept_drag(self, event):
        if not self.acceptDrops():
            event.ignore()
        elif self._is_self_drag(event):
            event.acceptProposedAction()
        elif _image_paths(event.mimeData()) and event.possibleActions() & Qt.CopyAction:
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragEnterEvent(self, e):
        self._accept_drag(e)

    def dragMoveEvent(self, e):
        self._accept_drag(e)

    def _move_row(self, e) -> None:
        """内部重排：自己 take/insert，避免 QListWidget 序列化时丢掉 UserRole。"""
        if not self.acceptDrops():
            return
        src = self._drag_row
        row = self.indexAt(e.pos()).row()
        if row < 0:
            row = self.count()
        if src < 0 or row == src or row == src + 1:
            return
        item = self.takeItem(src)
        if item is None:
            return
        if row > src:
            row -= 1
        self.insertItem(row, item)
        self.setCurrentRow(row)
        self.orderChanged.emit()

    def dropEvent(self, e):
        if not self.acceptDrops():
            e.ignore()
            return
        if self._is_self_drag(e):
            e.acceptProposedAction()
            self._move_row(e)
            return
        self._accept_drag(e)
        if e.isAccepted():
            self.filesDropped.emit(_image_paths(e.mimeData()))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.selectedItems():
            self.deleteRequested.emit()
            return
        if e.matches(QKeySequence.Paste):
            self.pasteRequested.emit()
            return
        super().keyPressEvent(e)


# ---------------------------------------------------------------- 基础控件
class MarkdownEdit(QPlainTextEdit):
    """正文编辑框只接收支持的图片，其他内容交给原生文本框。"""

    imageFilesAdded = pyqtSignal(list)
    imagePasted = pyqtSignal(QImage)

    def __init__(self, placeholder: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("Editor")
        self.setPlaceholderText(placeholder)
        self.setTabChangesFocus(True)
        self.setFont(reading_font(self.font(), reading_size()))

    def _accepts_images(self, source) -> bool:
        if not source:
            return False
        if source.hasImage() and self.receivers(self.imagePasted):
            return True
        return bool(self.receivers(self.imageFilesAdded) and _image_paths(source))

    def canInsertFromMimeData(self, source):  # noqa: N802
        if self.isReadOnly() or not source:
            return False
        return self._accepts_images(source) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):  # noqa: N802
        if self.isReadOnly() or not source:
            return
        files = _image_paths(source)
        if files and self.receivers(self.imageFilesAdded):
            self.imageFilesAdded.emit(files)
            return
        if source.hasImage() and self.receivers(self.imagePasted):
            image = source.imageData()
            if isinstance(image, QPixmap):
                image = image.toImage()
            if isinstance(image, QImage) and not image.isNull():
                self.imagePasted.emit(image)
                return
        super().insertFromMimeData(source)

    def _handle_drag(self, event, native_event):
        if not self._accepts_images(event.mimeData()):
            native_event(event)
            return
        if self.isReadOnly() or not event.possibleActions() & Qt.CopyAction:
            event.ignore()
            return
        # 让 Qt 自己绘制拖动光标并定位插入点，外部图片只允许复制。
        native_event(event)
        if event.isAccepted():
            event.setDropAction(Qt.CopyAction)

    def dragEnterEvent(self, e):  # noqa: N802
        self._handle_drag(e, super().dragEnterEvent)

    def dragMoveEvent(self, e):  # noqa: N802
        self._handle_drag(e, super().dragMoveEvent)

    def dropEvent(self, e):  # noqa: N802
        self._handle_drag(e, super().dropEvent)


class _ImageCanvas(QLabel):
    def __init__(self):
        super().__init__()
        self.image = QPixmap()
        self.setAlignment(Qt.AlignCenter)

    def paintEvent(self, event):  # noqa: N802
        if self.image.isNull():
            super().paintEvent(event)
            return
        visible = QRectF(event.rect())
        sx = self.image.width() / self.width()
        sy = self.image.height() / self.height()
        source = QRectF(visible.x() * sx, visible.y() * sy, visible.width() * sx, visible.height() * sy)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(visible, self.image, source)


class ImageViewer(QDialog):
    """双击图片后的大图查看。"""

    IMAGE_CACHE_BYTES = 96 * 1024 * 1024

    def __init__(self, paths: list[str], start: int, parent=None):
        super().__init__(parent)
        self.paths = paths
        self.idx = start
        self.setWindowTitle("查看图片")
        self.resize(1000, 720)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self._pm = QPixmap()
        self._images = OrderedDict()
        self.zoom = 0.0  # 0 = 适应窗口，其它值是相对原始尺寸的倍数
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.viewport().setAutoFillBackground(False)
        self.label = _ImageCanvas()
        self.label.installEventFilter(self)
        self.scroll.viewport().installEventFilter(self)
        self.scroll.setWidget(self.label)
        lay.addWidget(self.scroll, 1)
        bar = QHBoxLayout()
        bar.setContentsMargins(12, 6, 12, 10)
        prev = QPushButton("‹ 上一张")
        prev.setCursor(Qt.PointingHandCursor)
        prev.clicked.connect(lambda: self._step(-1))
        bar.addWidget(prev)
        bar.addStretch(1)
        self.counter = QLabel(objectName="ViewerCounter")
        bar.addWidget(self.counter)
        bar.addStretch(1)
        nxt = QPushButton("下一张 ›")
        nxt.setCursor(Qt.PointingHandCursor)
        nxt.clicked.connect(lambda: self._step(1))
        bar.addWidget(nxt)
        lay.addLayout(bar)
        self._render()

    def _step(self, d: int):
        if not self.paths:
            return
        self.idx = (self.idx + d) % len(self.paths)
        self._render()

    def _render(self):
        if not self.paths:
            return
        self._pm = self._source_image(Path(self.paths[self.idx]))
        self.label.image = self._pm
        if self._pm.isNull():
            self.label.setText("图片无法读取")
            self.label.adjustSize()
        else:
            self.label.setText("")
            self._apply_zoom()
        self._update_counter()

    def _source_image(self, path: Path) -> QPixmap:
        entry = self._images.pop(path, None)
        try:
            version = file_revision(path)
        except OSError:
            return QPixmap()
        if entry is not None and entry[0] == version:
            self._images[path] = entry
            return entry[1]
        image = QPixmap(str(path))
        cost = image.width() * image.height() * 4
        if 0 < cost <= self.IMAGE_CACHE_BYTES:
            self._images[path] = (version, image, cost)
            while len(self._images) > 2 or sum(item[2] for item in self._images.values()) > self.IMAGE_CACHE_BYTES:
                self._images.popitem(last=False)
        return image

    def _update_counter(self):
        pct = "" if self.zoom <= 0 else f" · {int(self.zoom * 100)}%"
        self.counter.setText(f"{self.idx + 1} / {len(self.paths)}{pct} · 滚轮缩放")

    def _fit_scale(self):
        box = self.scroll.viewport().size()
        return min(1.0, max(80, box.width() - 8) / self._pm.width(),
                   max(80, box.height() - 8) / self._pm.height())

    def _apply_zoom(self):
        if self._pm.isNull():
            return
        scale = self.zoom or self._fit_scale()
        self.label.resize(max(1, int(self._pm.width() * scale)), max(1, int(self._pm.height() * scale)))
        self.label.update()

    def eventFilter(self, watched, event):  # noqa: N802
        kind = event.type()
        viewport = self.scroll.viewport()
        if watched is viewport and kind == QEvent.Resize and self.zoom <= 0:
            self._apply_zoom()
        elif watched in (self.label, viewport) and kind == QEvent.Wheel:
            self.wheelEvent(event)
            return event.isAccepted()
        return super().eventFilter(watched, event)

    def wheelEvent(self, e):  # noqa: N802
        delta = e.angleDelta().y() or e.pixelDelta().y()
        if self._pm.isNull() or not delta:
            e.ignore()
            return
        cursor = e.globalPos()
        before = self.label.mapFromGlobal(cursor)
        x = min(1.0, max(0.0, before.x() / self.label.width()))
        y = min(1.0, max(0.0, before.y() / self.label.height()))
        fit = self._fit_scale()
        cur = self.zoom or fit
        self.zoom = max(min(0.1, fit), min(8.0, cur * 1.25 ** (delta / 120)))
        self._apply_zoom()
        after = self.label.mapFromGlobal(cursor)
        horizontal = self.scroll.horizontalScrollBar()
        vertical = self.scroll.verticalScrollBar()
        horizontal.setValue(horizontal.value() + round(x * self.label.width() - after.x()))
        vertical.setValue(vertical.value() + round(y * self.label.height() - after.y()))
        self._update_counter()
        e.accept()

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        self.zoom = 0.0 if self.zoom > 0 else 1.0
        self._apply_zoom()
        self._update_counter()

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key_Left:
            self._step(-1)
        elif e.key() == Qt.Key_Right:
            self._step(1)
        elif e.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)


class NoteEditor(QWidget):
    contentChanged = pyqtSignal(str, object, str)  # note_id, changed body (None for metadata), title
    metaChanged = pyqtSignal()
    requestNewNote = pyqtSignal()
    actionsRequested = pyqtSignal()

    def __init__(self, lib: Library, parent=None, *, apply_action=None):
        super().__init__(parent)
        self.lib = lib
        self._apply_action = apply_action
        self.note: Note | None = None
        self._loading = False
        self._dirty = False
        self._readonly = False
        self._mode = "split"
        self._preview_stale = False
        self._todo_marks: dict[int, QTextCursor] = {}
        self._search = DocumentSearch()
        self._find_target = None
        self.setObjectName("NotePaper")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._build_ui()
        self.top_bar.hide()
        self.status_bar.hide()
        self._sync_editor_icons()
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(280)
        self._preview_timer.timeout.connect(self._refresh_preview)

    # ================= 文档 =================
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        self.top_bar = QWidget(objectName="DocumentHeading")
        heading = QVBoxLayout(self.top_bar)
        heading.setContentsMargins(24, 15, 20, 14)
        heading.setSpacing(6)
        topline = QHBoxLayout()
        topline.setSpacing(4)
        self.type_icon = QLabel(objectName="DocumentTypeIcon")
        self.type_icon.setFixedSize(25, 25)
        self.type_icon.setAlignment(Qt.AlignCenter)
        topline.addWidget(self.type_icon)
        self.badge = QLabel(objectName="DocumentType")
        topline.addWidget(self.badge)
        topline.addStretch(1)

        self.btn_pin = QToolButton(objectName="NoteAction")
        self.btn_pin.setText("置顶")
        self.btn_pin.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_pin.setCheckable(True)
        self.btn_pin.clicked.connect(self._toggle_pin)
        topline.addWidget(self.btn_pin)
        self.btn_color = QToolButton(objectName="NoteAction")
        self.btn_color.setText("标色")
        self.btn_color.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_color.setPopupMode(QToolButton.InstantPopup)
        colors = QMenu(self)
        for name, color in NOTE_COLORS:
            act = colors.addAction(color_icon(color), name)
            act.setData(color)
            act.setCheckable(True)
        colors.triggered.connect(lambda action: self._set_color(action.data()))
        self.btn_color.setMenu(colors)
        topline.addWidget(self.btn_color)
        self.btn_remind = QToolButton(objectName="NoteAction")
        self.btn_remind.setText("提醒")
        self.btn_remind.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_remind.setToolTip("设置提醒")
        self.btn_remind.clicked.connect(self._on_remind)
        topline.addWidget(self.btn_remind)
        self.btn_more = QToolButton(objectName="NoteAction")
        self.btn_more.setToolTip("笔记操作")
        self.btn_more.setAccessibleName("笔记操作")
        self.btn_more.clicked.connect(self.actionsRequested.emit)
        topline.addWidget(self.btn_more)
        heading.addLayout(topline)

        self.title_wrap = QWidget()
        title_row = QHBoxLayout(self.title_wrap)
        title_row.setContentsMargins(0, 0, 0, 0)
        self.title_edit = QLineEdit(objectName="NoteTitle")
        self.title_edit.setAccessibleName("笔记标题")
        self.title_edit.setPlaceholderText("输入标题")
        self.title_edit.textChanged.connect(self._on_title_changed)
        title_row.addWidget(self.title_edit)
        heading.addWidget(self.title_wrap)
        self.generated_title = QLabel(objectName="GeneratedTitle")
        self.generated_title.setTextFormat(Qt.PlainText)
        self.generated_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        heading.addWidget(self.generated_title)
        root.addWidget(self.top_bar)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.page_empty = QWidget()
        empty_layout = QVBoxLayout(self.page_empty)
        empty_layout.setAlignment(Qt.AlignCenter)
        hint = QLabel("选择或新建一条笔记", objectName="EmptyHint")
        empty_layout.addWidget(hint, alignment=Qt.AlignCenter)
        create = QPushButton("新建笔记", objectName="Primary")
        create.clicked.connect(self.requestNewNote.emit)
        empty_layout.addWidget(create, alignment=Qt.AlignCenter)
        self.stack.addWidget(self.page_empty)

        self._build_text_page()
        self._build_gallery_page()
        self._build_account_page()
        self._build_link_page()
        self._build_date_page()

        self.status_bar = QFrame(objectName="DocumentFooter")
        status = QHBoxLayout(self.status_bar)
        status.setContentsMargins(24, 0, 20, 0)
        status.setSpacing(12)
        self.status_bar.setFixedHeight(33)
        self.word_label = QLabel(objectName="WordLabel")
        self.save_state = QLabel(objectName="SaveState")
        self.feedback = QLabel(objectName="SaveState")
        self.feedback_timer = QTimer(self)
        self.feedback_timer.setSingleShot(True)
        self.feedback_timer.timeout.connect(self.feedback.clear)
        self.time_label = QLabel(objectName="TimeLabel")
        status.addWidget(self.word_label)
        status.addWidget(self.save_state)
        status.addWidget(self.feedback)
        status.addStretch(1)
        status.addWidget(self.time_label)
        root.addWidget(self.status_bar)

    def _build_text_page(self):
        self.page_text = QWidget()
        layout = QVBoxLayout(self.page_text)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.format_bar = QFrame(objectName="FormatBar")
        toolbar = QHBoxLayout(self.format_bar)
        toolbar.setContentsMargins(16, 6, 15, 6)
        toolbar.setSpacing(5)

        self.format_tools = QWidget()
        tools = QHBoxLayout(self.format_tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(2)
        actions = (
            ("B", "粗体 Ctrl+B", lambda: self._wrap("**", "**")),
            ("I", "斜体 Ctrl+I", lambda: self._wrap("*", "*")),
            ("S", "删除线", lambda: self._wrap("~~", "~~")),
            ("H1", "一级标题", lambda: self._prefix("# ")),
            ("H2", "二级标题", lambda: self._prefix("## ")),
            ("•", "列表", lambda: self._prefix("- ")),
            ("select", "待办 Ctrl+Shift+T", lambda: self._prefix("- [ ] ")),
            ("“", "引用", lambda: self._prefix("> ")),
            ("</>", "代码块", lambda: self._wrap("\n```\n", "\n```\n")),
            ("link", "链接 Ctrl+K", self._insert_link),
            ("gallery", "插入图片", self._pick_images),
        )
        self._toolbar_icons = {}
        for i, (label, tooltip, action) in enumerate(actions):
            if i in (3, 5, 8):
                divider = QFrame(objectName="FmtSep")
                divider.setFixedSize(1, 16)
                tools.addWidget(divider)
            button = QToolButton(objectName="FormatControl")
            button.setFixedSize(28 if label != "</>" else 34, 28)
            if label in ("select", "link", "gallery"):
                self._toolbar_icons[label] = button
                button.setIcon(glyph(label))
            else:
                button.setText(label)
            button.setToolTip(tooltip)
            button.setAccessibleName(tooltip)
            button.clicked.connect(action)
            tools.addWidget(button)
        toolbar.addWidget(self.format_tools)
        toolbar.addStretch(1)

        segments = QFrame(objectName="ModeSwitch")
        buttons = QHBoxLayout(segments)
        buttons.setContentsMargins(3, 3, 3, 3)
        buttons.setSpacing(2)
        self.mode_buttons = {}
        for mode, label in (("edit", "编辑"), ("split", "分屏"), ("preview", "阅读")):
            button = QToolButton(objectName="ModeOption")
            button.setText(label)
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.clicked.connect(lambda _=False, m=mode: self.set_mode(m, focus=True))
            self.mode_buttons[mode] = button
            buttons.addWidget(button)
        toolbar.addWidget(segments)
        layout.addWidget(self.format_bar)

        self._build_find_bar()
        layout.addWidget(self.find_bar)
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        self.edit = MarkdownEdit("开始写点什么……")
        self.edit.setAccessibleName("Markdown 正文")
        self._source_wheel = SmoothWheel(self.edit, wheel_scale=0.5, wheel_duration=175)
        self.edit.document().contentsChange.connect(
            lambda pos, removed, added: self._search.edited(self.edit, pos, removed, added))
        self.edit.textChanged.connect(self._on_text_changed)
        self.edit.imageFilesAdded.connect(self._add_images_from_files)
        self.edit.imagePasted.connect(self._paste_image)
        self.edit_panel = self._text_panel(self.edit, "Markdown", "SourceSheet")
        self.preview = QTextBrowser(objectName="Preview")
        self.preview.setAccessibleName("正文预览")
        self.preview.setFont(reading_font(self.preview.font(), reading_size()))
        self._preview_wheel = SmoothWheel(self.preview, wheel_scale=0.5, wheel_duration=175)
        self.preview.setOpenExternalLinks(True)
        self.preview.setOpenLinks(False)
        self.preview.anchorClicked.connect(self._on_anchor)
        self.preview.setFrameShape(QFrame.NoFrame)
        self.preview_panel = self._text_panel(self.preview, "预览", "PreviewSheet")
        self.splitter.addWidget(self.edit_panel)
        self.splitter.addWidget(self.preview_panel)
        layout.addWidget(self.splitter, 1)
        self.stack.addWidget(self.page_text)
        self.set_mode("split")
        self._setup_shortcuts()

    @staticmethod
    def _text_panel(widget, label, name):
        panel = QFrame(objectName=name)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        caption = QLabel(label, objectName="SheetCaption")
        layout.addWidget(caption)
        layout.addWidget(widget, 1)
        return panel

    def _build_find_bar(self):
        self.find_bar = QFrame(objectName="FindBar")
        self.find_bar.hide()
        find = QHBoxLayout(self.find_bar)
        find.setContentsMargins(16, 5, 15, 5)
        find.setSpacing(6)
        find.addStretch(1)
        self.find_scope = QLabel(objectName="FindScope")
        find.addWidget(self.find_scope)
        self.find_edit = QLineEdit()
        self.find_edit.setMaximumWidth(260)
        self.find_edit.setClearButtonEnabled(True)
        self.find_edit.textChanged.connect(lambda _: self._find_step(restart=True))
        self.find_edit.returnPressed.connect(self._find_step)
        find.addWidget(self.find_edit, 1)
        self.find_count = QLabel(objectName="FindCount")
        self.find_count.setAlignment(Qt.AlignCenter)
        self.find_count.setMinimumWidth(52)
        find.addWidget(self.find_count)

        def button(icon, title, callback):
            control = QToolButton()
            control.setAccessibleName(title)
            control.setToolTip(title)
            control.setCursor(Qt.PointingHandCursor)
            control.setIconSize(QSize(16, 16))
            control.clicked.connect(lambda _: callback())
            self._toolbar_icons[icon] = control
            find.addWidget(control)
            return control

        self.find_previous = button("chevron-up", "上一处  Shift+Enter", lambda: self._find_step(False))
        self.find_next = button("chevron", "下一处  Enter", self._find_step)
        button("close", "关闭查找  Esc", self.hide_find)
        self._show_match_count(0)

    def _setup_shortcuts(self):
        def add(seq, fn, ctx=Qt.WidgetShortcut):
            sc = QShortcut(QKeySequence(seq), self.edit)
            sc.setContext(ctx)
            sc.activated.connect(fn)
            return sc

        self.find_shortcut = add(QKeySequence.Find, self.show_find)
        add("Ctrl+B", lambda: self._wrap("**", "**"))
        add("Ctrl+I", lambda: self._wrap("*", "*"))
        add("Ctrl+K", self._insert_link)
        add("Ctrl+Shift+T", lambda: self._prefix("- [ ] "))
        add("Ctrl+Shift+1", lambda: self._prefix("# "))
        add("Ctrl+Shift+2", lambda: self._prefix("## "))
        for key in ("Shift+Return", "Shift+Enter"):
            up = QShortcut(QKeySequence(key), self.find_edit)
            up.setContext(Qt.WidgetShortcut)
            up.activated.connect(lambda: self._find_step(False))
        esc = QShortcut(QKeySequence(Qt.Key_Escape), self.find_bar)
        esc.setContext(Qt.WidgetWithChildrenShortcut)
        esc.activated.connect(self.hide_find)
        for key, forward in (("F3", True), ("Shift+F3", False)):
            shortcut = QShortcut(QKeySequence(key), self.page_text)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda f=forward: self._navigate_find(f))

    def _navigate_find(self, forward):
        if self.find_bar.isVisible():
            self._find_step(forward)
        else:
            self.show_find()

    def _set_find_target(self, field):
        if field is not self._find_target:
            self._search.clear_selection()
        self._find_target = field
        label = "在预览中查找" if field is self.preview else "在正文中查找"
        self.find_scope.setText("预览" if field is self.preview else "正文")
        self.find_scope.setVisible(self._mode == "split")
        self.find_edit.setPlaceholderText("查找…" if self._mode == "split" else label + "…")
        self.find_edit.setAccessibleName(label)

    def show_find(self):
        if not self.note or self.note.type not in ("note", "article"):
            return
        field = self.preview if self._mode == "preview" else self.edit
        if self._mode == "split":
            if self.preview.hasFocus():
                field = self.preview
            elif self.find_bar.isVisible() and not self.edit.hasFocus():
                field = self._find_target
        self._set_find_target(field)
        if field is self.preview:
            self.ensure_preview()
        text = field.textCursor().selectedText()
        self.find_bar.show()
        if text and not any(ch in text for ch in "\n\r\u2028\u2029"):
            with QSignalBlocker(self.find_edit):
                self.find_edit.setText(text)
        self.find_edit.setFocus()
        self.find_edit.selectAll()
        self._find_step(navigate=False)

    def hide_find(self):
        self.find_bar.hide()
        self._search.clear()
        if self._find_target is not None:
            self._find_target.setFocus()

    def _show_match_count(self, total):
        label = f"{total} 处" if total else "无匹配"
        self.find_count.setText(label if self.find_edit.text() else "")
        self.find_previous.setEnabled(total > 0)
        self.find_next.setEnabled(total > 0)

    def _find_step(self, forward: bool = True, restart: bool = False, *, navigate: bool = True):
        if self.find_bar.isHidden():
            return
        field = self._find_target
        needle = self.find_edit.text()
        total = self._search.find(field, needle, forward=forward, restart=restart, navigate=navigate)
        self._show_match_count(total)
        if restart and not total:
            self._search.clear_selection()

    def _refresh_find(self, field):
        if not self.find_bar.isHidden() and field is self._find_target:
            self._find_step(navigate=False)

    @staticmethod
    def _field_card(title: str):
        card = QFrame(objectName="FieldCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(10)
        layout.addWidget(QLabel(title, objectName="FieldHeading"))
        return card, layout

    def _build_gallery_page(self):
        self.page_gallery = QWidget()
        layout = QHBoxLayout(self.page_gallery)
        layout.setContentsMargins(20, 15, 20, 14)
        layout.setSpacing(14)

        gallery = QWidget()
        page = QVBoxLayout(gallery)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(9)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("图片", objectName="FieldHeading"))
        self.gallery_hint = QLabel(objectName="GalleryHint")
        bar.addWidget(self.gallery_hint)
        bar.addStretch(1)
        self.add_images_button = QPushButton("添加图片", objectName="MiniPrimary")
        self.add_images_button.setIcon(glyph("add", "on_accent"))
        self.add_images_button.clicked.connect(self._pick_images)
        bar.addWidget(self.add_images_button)
        page.addLayout(bar)

        self.wall = ImageWall()
        self.wall.filesDropped.connect(self._add_images_from_files)
        self.wall.pasteRequested.connect(self._paste_wall_image)
        self.wall.deleteRequested.connect(self._remove_selected_images)
        self.wall.orderChanged.connect(self._on_wall_reordered)
        self.wall.setViewMode(QListWidget.IconMode)
        self.wall.setIconSize(QSize(155, 155))
        self.wall.setGridSize(QSize(168, 168))
        self.wall.setResizeMode(QListWidget.Adjust)
        self.wall.setMovement(QListWidget.Static)
        self.wall.setWordWrap(True)
        self.wall.setObjectName("Wall")
        self.wall.setVerticalScrollBar(AutoFadeScrollBar(Qt.Vertical, self.wall))
        self.wall.itemActivated.connect(self._open_viewer)
        self.wall.setAccessibleName("图片列表")
        self.wall.setAccessibleDescription("双击或按 Enter 查看大图，按 Shift+F10 打开图片菜单")
        self.wall.setContextMenuPolicy(Qt.CustomContextMenu)
        self.wall.customContextMenuRequested.connect(self._wall_menu)
        page.addWidget(self.wall, 1)
        layout.addWidget(gallery, 2)

        card, fields = self._field_card("图片说明")
        self.gallery_desc = MarkdownEdit("给这组图片写点说明……")
        self.gallery_desc.setAccessibleName("图片说明")
        self.gallery_desc.setObjectName("FieldDescription")
        self.gallery_desc.textChanged.connect(self._on_desc_changed)
        fields.addWidget(self.gallery_desc, 1)
        layout.addWidget(card, 1)
        self.stack.addWidget(self.page_gallery)

    def _build_account_page(self):
        self.page_account = QWidget()
        columns = QHBoxLayout(self.page_account)
        columns.setContentsMargins(20, 15, 20, 14)
        columns.setSpacing(14)
        login_card, login = self._field_card("登录凭据")

        login.addWidget(QLabel("账号", objectName="FieldLabel"))
        account_row = QHBoxLayout()
        account_row.setSpacing(5)
        self.account_edit = QLineEdit()
        self.account_edit.setAccessibleName("账号")
        self.account_edit.setPlaceholderText("未填写")
        self.account_edit.textChanged.connect(self._on_field_changed)
        account_row.addWidget(self.account_edit, 1)
        copy_account = QToolButton()
        copy_account.setText("复制")
        copy_account.setAccessibleName("复制账号")
        copy_account.clicked.connect(lambda _=False: self._copy(self.account_edit.text()))
        account_row.addWidget(copy_account)
        login.addLayout(account_row)

        login.addWidget(QLabel("密码", objectName="FieldLabel"))
        pw_row = QHBoxLayout()
        pw_row.setSpacing(5)
        self.password_edit = QLineEdit()
        self.password_edit.setAccessibleName("密码")
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("未设置")
        self.password_edit.textChanged.connect(self._on_password_typed)
        pw_row.addWidget(self.password_edit, 1)
        self.btn_pw_view = QToolButton()
        self.btn_pw_view.setText("查看")
        self.btn_pw_view.setToolTip("输入解析密码后显示明文")
        self.btn_pw_view.clicked.connect(self._toggle_pw_view)
        pw_row.addWidget(self.btn_pw_view)
        self.btn_pw_edit = QToolButton()
        self.btn_pw_edit.setText("设置")
        self.btn_pw_edit.setToolTip("换一条新密码")
        self.btn_pw_edit.clicked.connect(self._edit_password)
        pw_row.addWidget(self.btn_pw_edit)
        copy_pw = QToolButton()
        copy_pw.setText("复制")
        copy_pw.setAccessibleName("复制密码")
        copy_pw.clicked.connect(self._copy_password)
        pw_row.addWidget(copy_pw)
        login.addLayout(pw_row)
        self._pw_state = "masked"
        self._pw_timer = QTimer(self)
        self._pw_timer.setSingleShot(True)
        self._pw_timer.timeout.connect(self._hide_password)
        self._window_hooked = False
        self.account_tip = QLabel(
            "账号名与备注是明文，随手可看；密码用解析密码加密后保存，查看时要再输一次。",
            objectName="AccountTip",
        )
        self.account_tip.setWordWrap(True)
        login.addWidget(self.account_tip)
        columns.addWidget(login_card, 3, Qt.AlignTop)

        remark_card, remark = self._field_card("账号备注")
        self.remark_edit = QLineEdit()
        self.remark_edit.setAccessibleName("账号备注")
        self.remark_edit.setPlaceholderText("例如账号的用途")
        self.remark_edit.textChanged.connect(self._on_field_changed)
        remark.addWidget(self.remark_edit)
        columns.addWidget(remark_card, 2, Qt.AlignTop)
        self.stack.addWidget(self.page_account)

    # ---- 账号密码：看得到、但要有解析密码 ----
    def _sync_pw_placeholder(self):
        n = self.note
        has = bool(n and n.password)
        self.password_edit.setPlaceholderText(
            "已加密保存，点「查看」并输入解析密码" if has else "未设置"
        )
        self.btn_pw_view.setEnabled(has)
        self.btn_pw_edit.setText("修改" if has else "设置")

    def _reset_password_widget(self):
        self._pw_timer.stop()
        self._pw_state = "masked"
        # 这里不要直接写 self._loading：调用方（set_note）可能正处在批量加载中，
        # 被改成 False 后后续 setText 会触发 _emit，把半加载的状态存回去。
        previous = self._loading
        self._loading = True
        self.password_edit.clear()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setReadOnly(self._readonly)
        self._loading = previous
        self.btn_pw_view.setText("查看")
        self._sync_pw_placeholder()

    def _on_password_typed(self):
        if self._loading or not self.note or self.note.type != "account":
            return
        if self._pw_state != "edit":
            return
        self.note.password_plain = self.password_edit.text()
        self._emit()

    def _ensure_vault(self) -> bool:
        vault = current_vault()
        if vault is None:
            dlg_error(self.window(), "密码模块没准备好", "重启程序再试。")
            return False
        if vault.enabled:
            return True
        if not confirm(
            self.window(),
            "先设一个解析密码",
            "账号密码要加密保存，得先有一个解析密码。\n"
            "它只用来解开本机的账号密码，忘了就解不开，请记在找得回来的地方。",
            ok_text="设置",
        ):
            return False
        dlg = VaultDialog(self.window(), vault, VaultDialog.MODE_CREATE)
        if dlg.exec_() != QDialog.Accepted:
            return False
        if self.lib is not None:
            self.lib.seal_passwords(vault)
        return True

    def _unlock_vault(self, reason: str) -> bool:
        vault = current_vault()
        if vault is None or not vault.enabled:
            return self._ensure_vault()
        if vault.unlocked:
            return True
        dlg = VaultDialog(self.window(), vault, VaultDialog.MODE_UNLOCK, reason=reason)
        if dlg.exec_() != QDialog.Accepted:
            return False
        return vault.unlocked

    def _toggle_pw_view(self):
        """按钮在「查看 / 隐藏」之间来回切。

        这个按钮的文字会变，但点击目标只能有一个入口，否则显示态点「隐藏」
        又走回 _view_password（表现得像没反应）。
        """
        if self._pw_state == "shown":
            self._hide_password()
        else:
            self._view_password()

    def _view_password(self):
        n = self.note
        if n is None or n.type != "account":
            return
        if self._pw_state == "shown":
            return
        if not n.password:
            self._edit_password()
            return
        if not self._unlock_vault("查看密码需要解析密码。"):
            return
        vault = current_vault()
        try:
            plain = vault.unseal(n.password, n.id)
        except SecretError as exc:
            dlg_error(self.window(), "解不开这段密码", str(exc))
            return
        self._pw_timer.stop()
        self._loading = True
        self.password_edit.setText(plain)
        self.password_edit.setEchoMode(QLineEdit.Normal)
        # 显示的是给眼睛看的，不允许顺手改：改密码要走「修改」
        self.password_edit.setReadOnly(True)
        self._loading = False
        self._pw_state = "shown"
        self.btn_pw_view.setText("隐藏")
        self._pw_timer.start(45_000)

    def _hide_password(self):
        if self._pw_state != "shown":
            return
        self._reset_password_widget()

    def _edit_password(self):
        n = self.note
        if n is None or n.type != "account" or self._readonly:
            return
        if not self._ensure_vault():
            return
        if n.password and not self._unlock_vault("改密码前先解锁一次。"):
            return
        self._pw_timer.stop()
        self._loading = True
        self.password_edit.clear()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setReadOnly(False)
        self.password_edit.setPlaceholderText("输入新密码，留空表示清除")
        self._loading = False
        self._pw_state = "edit"
        self.btn_pw_view.setText("查看")
        self.password_edit.setFocus()

    def _copy_password(self):
        n = self.note
        if n is None or n.type != "account" or not n.password:
            return
        if self._pw_state == "shown":
            self._copy(self.password_edit.text())
            return
        if not self._unlock_vault("复制密码需要解析密码。"):
            return
        vault = current_vault()
        try:
            plain = vault.unseal(n.password, n.id)
        except SecretError as exc:
            dlg_error(self.window(), "解不开这段密码", str(exc))
            return
        self._copy(plain)

    def hook_window(self, host):
        """由主窗口在搭好界面后调用：把失活事件转进来。

        不在 showEvent 里自己找父窗口——editor 显示时父链可能还没接上主窗口，
        挂载会静默失败（实测 showEvent 里拿到的 window() 仍是自己）。
        """
        if host is None or host is self or self._window_hooked:
            return
        host.installEventFilter(self)
        self._window_hooked = True
        self._host = host

    def eventFilter(self, watched, event):  # noqa: N802
        # 切到别的程序就立刻把明文收起来，别让「查看」的结果一直摆在屏幕上
        if (
            self._window_hooked
            and watched is getattr(self, "_host", None)
            and event.type() == QEvent.WindowDeactivate
            and self._pw_state == "shown"
        ):
            self._hide_password()
        return super().eventFilter(watched, event)

    def _build_link_page(self):
        self.page_link = QWidget()
        layout = QVBoxLayout(self.page_link)
        layout.setContentsMargins(20, 15, 20, 14)
        layout.setSpacing(14)
        address_card, address = self._field_card("链接地址")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.url_edit = QLineEdit()
        self.url_edit.setAccessibleName("链接地址")
        self.url_edit.setPlaceholderText("https://")
        self.url_edit.textChanged.connect(self._on_field_changed)
        row.addWidget(self.url_edit, 1)
        open_link = QPushButton("打开链接", objectName="MiniPrimary")
        open_link.clicked.connect(self._open_url)
        row.addWidget(open_link)
        address.addLayout(row)
        layout.addWidget(address_card)

        description_card, description = self._field_card("链接说明")
        self.link_desc = MarkdownEdit("写下这条链接的说明……")
        self.link_desc.setAccessibleName("链接说明")
        self.link_desc.setObjectName("FieldDescription")
        self.link_desc.textChanged.connect(self._on_desc_changed)
        description.addWidget(self.link_desc, 1)
        layout.addWidget(description_card, 1)
        self.stack.addWidget(self.page_link)

    def _build_date_page(self):
        self.page_date = QWidget()
        columns = QHBoxLayout(self.page_date)
        columns.setContentsMargins(20, 15, 20, 14)
        columns.setSpacing(14)
        display = QFrame(objectName="DateHero")
        summary = QVBoxLayout(display)
        summary.setContentsMargins(22, 22, 22, 24)
        summary.setSpacing(12)
        self.date_icon = QLabel(objectName="DateHeroIcon")
        self.date_icon.setPixmap(glyph("date", "accent_text").pixmap(27))
        summary.addWidget(self.date_icon)
        self.date_big = QLabel(objectName="DateBig")
        self.date_big.setWordWrap(True)
        summary.addWidget(self.date_big)
        self.date_sub = QLabel(objectName="DateSub")
        self.date_sub.setWordWrap(True)
        summary.addWidget(self.date_sub)
        columns.addWidget(display, 2, Qt.AlignTop)

        right = QWidget()
        sections = QVBoxLayout(right)
        sections.setContentsMargins(0, 0, 0, 0)
        sections.setSpacing(12)
        date_card, form = self._field_card("日期设置")
        recurrence = QHBoxLayout()
        self.date_type = ChoiceBox()
        self.date_type.addItems(["固定日期", "每年重复"])
        self.date_type.currentIndexChanged.connect(self._on_date_changed)
        recurrence.addWidget(self.date_type, 1)
        self.date_lunar = QCheckBox("农历")
        self.date_lunar.toggled.connect(self._on_date_changed)
        recurrence.addWidget(self.date_lunar)
        form.addLayout(recurrence)

        parts = QHBoxLayout()
        parts.setSpacing(7)
        for attr, label, minimum, maximum in (
            ("date_year", "年", 1900, 2200), ("date_month", "月", 1, 12), ("date_day", "日", 1, 31),
        ):
            field = QSpinBox()
            field.setRange(minimum, maximum)
            field.setButtonSymbols(QSpinBox.NoButtons)
            field.setAlignment(Qt.AlignCenter)
            field.setAccessibleName(label)
            field.setMinimumWidth(45)
            field.valueChanged.connect(self._on_date_changed)
            setattr(self, attr, field)
            parts.addWidget(field, 1)
            caption = QLabel(label, objectName="FieldLabel")
            if attr == "date_year":
                self.year_label = caption
            parts.addWidget(caption)
        form.addLayout(parts)
        sections.addWidget(date_card)

        description_card, description = self._field_card("这个日子的说明")
        self.date_desc = MarkdownEdit("写下这个日子对你的意义……")
        self.date_desc.setAccessibleName("日期说明")
        self.date_desc.setObjectName("FieldDescription")
        self.date_desc.textChanged.connect(self._on_desc_changed)
        description.addWidget(self.date_desc, 1)
        sections.addWidget(description_card, 1)
        columns.addWidget(right, 3)
        self.stack.addWidget(self.page_date)

    # ================= 数据 =================
    def set_library(self, lib: Library):
        self.lib = lib

    def set_note(self, note: Note | None, focus: bool = True, *, defer_preview: bool = False):
        self.feedback_timer.stop()
        self.feedback.clear()
        previous_id = self.note.id if self.note else None
        self._preview_timer.stop()
        self._preview_stale = False
        self._todo_marks.clear()
        self._search.clear()
        if not note or note.id != previous_id or note.type not in ("note", "article"):
            self.find_bar.hide()
            self.find_edit.clear()
            self._show_match_count(0)
            self._find_target = None
        self.note = note
        self._loading = True
        if note is None:
            self.stack.setCurrentWidget(self.page_empty)
            self.top_bar.hide()
            self.status_bar.hide()
            self.word_label.setText("")
            self.time_label.setText("")
            self._loading = False
            return

        self.top_bar.show()
        self.status_bar.show()
        self._reset_password_widget()
        self.badge.setText(TYPE_LABELS.get(note.type, "笔记"))
        self.title_edit.blockSignals(True)
        self.title_edit.setText(note.title or "")
        self.title_edit.blockSignals(False)
        titled = note.type in ("article", "account", "link", "date")
        self.title_wrap.setVisible(titled)
        self.generated_title.setVisible(not titled)

        content = self.lib.content(note.id)
        page = {
            "note": self.page_text,
            "article": self.page_text,
            "gallery": self.page_gallery,
            "account": self.page_account,
            "link": self.page_link,
            "date": self.page_date,
        }.get(note.type, self.page_text)
        previous_page = self.stack.currentWidget()
        self.stack.setCurrentWidget(page)
        if previous_page is not page:
            fade_in(page, FAST, 0.55, 1.0)  # 换到另一种笔记类型时轻轻出现一次

        if note.type in ("note", "article"):
            self.edit.blockSignals(True)
            self.edit.setPlainText(content)
            self.edit.blockSignals(False)
            self._refresh_find(self.edit)
            self._preview_stale = True
            if note.id != previous_id:
                self.preview.verticalScrollBar().setValue(0)
            if not defer_preview:
                self.ensure_preview()
        elif note.type == "gallery":
            self.gallery_desc.blockSignals(True)
            self.gallery_desc.setPlainText(content)
            self.gallery_desc.blockSignals(False)
            self._reload_wall()
        elif note.type == "link":
            self.url_edit.blockSignals(True)
            self.url_edit.setText(note.url or "")
            self.url_edit.blockSignals(False)
            self.link_desc.blockSignals(True)
            self.link_desc.setPlainText(content)
            self.link_desc.blockSignals(False)
        elif note.type == "date":
            d = note.date or {}
            import datetime as _dt

            yearly = d.get("type") == 1
            year = d.get("year")
            if not year or int(year) < 1900:
                year = _dt.date.today().year
            self.date_type.setCurrentIndex(1 if yearly else 0)
            self.date_year.setValue(int(year))
            self.date_year.setVisible(not yearly)
            self.year_label.setVisible(not yearly)
            self.date_month.setValue(int(d.get("month") or 1))
            self.date_day.setValue(int(d.get("dayOfMonth") or 1))
            self.date_lunar.setChecked(bool(d.get("isLunar")))
            for w in (self.date_type, self.date_year, self.date_month, self.date_day, self.date_lunar):
                w.blockSignals(False)
            self.date_desc.blockSignals(True)
            self.date_desc.setPlainText(content)
            self.date_desc.blockSignals(False)
            self._update_date_card()
        elif note.type == "account":
            # 密码框交给 _reset_password_widget 管：这里只填明文可读的账号与备注。
            # 绝不能把 password 字段（此时是 HLP1 密文）塞进输入框——那会把密文摆在界面上，
            # 用户框选复制就能拿到整串密文，点「查看」反而还要再输一次解析密码。
            for w, v in ((self.account_edit, note.account), (self.remark_edit, note.remark)):
                w.blockSignals(True)
                w.setText(v or "")
                w.blockSignals(False)

        self._apply_readonly(note.state == "trash" or note.id in self.lib.unreadable)
        self._dirty = False
        self.refresh_note_meta()
        self._loading = False
        if focus:
            self.focus_document()

    def focus_document(self):
        if not self.note:
            return
        if self.note.type in ("note", "article") and self._mode == "preview":
            widget = self.preview
        elif self.title_wrap.isVisible() and not self.title_edit.text() and self.note.state != "trash":
            widget = self.title_edit
        else:
            widget = self._content_widget()
        widget.setFocus()

    def _sync_editor_icons(self):
        self.btn_pin.setIcon(glyph("pin"))
        self.btn_more.setIcon(glyph("dots"))
        self.add_images_button.setIcon(glyph("add", "on_accent"))
        self.date_icon.setPixmap(glyph("date", "accent_text").pixmap(27))
        for key, button in self._toolbar_icons.items():
            button.setIcon(glyph(key))
        for action in self.btn_color.menu().actions():
            action.setIcon(color_icon(action.data()))

    def refresh_note_meta(self):
        if not self.note:
            return
        self.type_icon.setPixmap(glyph(self.note.type, "accent_text").pixmap(15))
        self.btn_color.setIcon(color_icon(self.note.color))
        for action in self.btn_color.menu().actions():
            action.setChecked(action.data() == self.note.color)
        self.btn_pin.setChecked(bool(self.note.pinned_at))
        pin_action = "取消置顶" if self.note.pinned_at else "置顶"
        self.btn_pin.setToolTip(pin_action)
        self.btn_pin.setAccessibleName(pin_action)
        self._sync_remind()
        readonly = self.note.state == "trash" or self.note.id in self.lib.unreadable
        if self._readonly != readonly:
            self._apply_readonly(readonly)
        self._update_meta_labels()

    def _content_widget(self) -> QWidget:
        if not self.note:
            return self.edit
        return {
            "note": self.edit,
            "article": self.edit,
            "gallery": self.gallery_desc,
            "link": self.link_desc,
            "date": self.date_desc,
            "account": self.account_edit,
        }.get(self.note.type, self.edit)

    def _update_meta_labels(self, text: str | None = None):
        if not self.note:
            return
        n = self.note
        if text is None:
            text = self.current_content()
        if n.type in ("note", "gallery"):
            title = n.display_title(text)
            if title != self.generated_title.text():
                self.generated_title.setText(title)
                self.generated_title.setToolTip(title)
        chars = len(text.strip())
        if n.type == "gallery":
            self.word_label.setText(f"{len(n.images)} 张图片 · 说明 {chars} 字")
        elif n.type == "account":
            self.word_label.setText("账号笔记")
        elif n.type == "date":
            self.word_label.setText(f"说明 {chars} 字" if chars else "")
        else:
            self.word_label.setText(f"{chars} 字")
        self.time_label.setText(f"创建 {human_time(n.created_at)}   更新 {human_time(n.updated_at)}")

    # ================= 编辑事件 =================
    def _emit(self, *, body_changed=False):
        if self._loading or not self.note or self._readonly:
            return
        self._dirty = True
        self.save_state.setText("编辑中…")
        # Reading a Qt document also normalizes line endings and nonbreaking spaces.
        # A title or account edit must not round-trip the Markdown through Qt.
        content = self.current_content() if body_changed else None
        if body_changed:
            self._update_meta_labels(content)
        self.contentChanged.emit(self.note.id, content, self.note.title or "")

    def _on_text_changed(self):
        self._emit(body_changed=True)
        self._refresh_find(self.edit)
        self._preview_stale = True
        if self.preview.isVisible():
            self._preview_timer.start()

    def _on_desc_changed(self):
        self._emit(body_changed=True)

    def _on_title_changed(self, text: str):
        if self._loading or not self.note:
            return
        self.note.title = text
        self._emit()

    def _on_field_changed(self):
        if self._loading or not self.note:
            return
        n = self.note
        if n.type == "account":
            n.account = self.account_edit.text()
            n.remark = self.remark_edit.text()
        elif n.type == "link":
            n.url = self.url_edit.text() or None
        self._emit()

    def _on_date_changed(self):
        if self._loading or not self.note or self._readonly:
            return
        yearly = self.date_type.currentIndex() == 1
        self.date_year.setVisible(not yearly)
        if hasattr(self, "year_label"):
            self.year_label.setVisible(not yearly)
        self.note.date = {
            "type": self.date_type.currentIndex(),
            "year": self.date_year.value(),
            "month": self.date_month.value(),
            "dayOfMonth": self.date_day.value(),
            "isLunar": self.date_lunar.isChecked(),
            "dayOfWeek": -1,
        }
        self._update_date_card()
        self._emit()

    def _update_date_card(self):
        y, m, d = self.date_year.value(), self.date_month.value(), self.date_day.value()
        self.date_big.setText(f"{m} 月 {d} 日")
        parts = []
        if self.date_type.currentIndex() == 0:
            parts.append(f"{y} 年")
        else:
            parts.append("每年重复")
        parts.append("农历" if self.date_lunar.isChecked() else "公历")
        delta = date_countdown(
            {
                "type": self.date_type.currentIndex(),
                "year": y,
                "month": m,
                "dayOfMonth": d,
            }
        )
        if delta:
            parts.append(delta)
        self.date_sub.setText(" · ".join(parts))

    # ================= 正文 =================
    def current_content(self) -> str:
        if not self.note:
            return ""
        return {
            "note": self.edit.toPlainText,
            "article": self.edit.toPlainText,
            "gallery": self.gallery_desc.toPlainText,
            "link": self.link_desc.toPlainText,
            "date": self.date_desc.toPlainText,
            "account": lambda: "",
        }.get(self.note.type, self.edit.toPlainText)()

    def flush_note(self) -> Note | None:
        if not self.note:
            return None
        n = self.note
        if self.title_wrap.isVisible():
            n.title = self.title_edit.text().strip() or None
        if n.type == "link":
            n.url = self.url_edit.text() or None
            n.description = self.link_desc.toPlainText().strip() or None
        elif n.type == "gallery":
            n.description = self.gallery_desc.toPlainText().strip() or None
        elif n.type == "date":
            n.description = self.date_desc.toPlainText().strip() or None
        elif n.type == "account":
            n.account = self.account_edit.text()
            n.remark = self.remark_edit.text()
            if self._pw_state == "edit":
                vault = current_vault()
                plain = self.password_edit.text()
                if vault is not None and vault.unlocked:
                    n.password = vault.seal(plain, n.id) if plain else ""
                    n.password_plain = plain
        elif n.type == "date":
            n.date = {
                "type": self.date_type.currentIndex(),
                "year": self.date_year.value(),
                "month": self.date_month.value(),
                "dayOfMonth": self.date_day.value(),
                "isLunar": self.date_lunar.isChecked(),
                "dayOfWeek": -1,
            }
        return n

    def _on_wall_reordered(self):
        if self._readonly or not self.note or self.note.type != "gallery":
            return
        order = [self.wall.item(i).data(Qt.UserRole + 1) for i in range(self.wall.count())]
        if len(order) == len(self.note.images) and order != self.note.images:
            self._save_gallery(order, reload=False)

    def _save_gallery(self, images: list[str], *, reload=True) -> bool:
        previous = self.note.images
        self.note.images = images
        try:
            self.lib.save()
        except OSError:
            self.note.images = previous
            self._reload_wall()
            self._flash("图库保存失败，已恢复原来的图片和顺序")
            return False
        if reload:
            self._reload_wall()
        self.metaChanged.emit()
        return True

    # ================= 图片墙 =================
    def _reload_wall(self):
        self.wall.clear()
        if not self.note:
            return
        for rel in self.note.images:
            p = self.lib.attachment_abspath(rel)
            item = QListWidgetItem()
            try:
                version = file_revision(p)
            except OSError:
                item.setText("图片缺失")
            else:
                try:
                    item.setIcon(_wall_thumbnail(p, version))
                except ValueError:
                    item.setText("无法读取图片")
            item.setData(Qt.UserRole, str(p))
            item.setData(Qt.UserRole + 1, rel)
            name = Path(rel).name
            item.setToolTip(name)
            item.setData(Qt.AccessibleTextRole, f"{name}，{item.text()}" if item.text() else name)
            self.wall.addItem(item)
        n = len(self.note.images)
        self.gallery_hint.setText(f"{n} 张" if n else "可拖入或粘贴")

    def _open_viewer(self, item: QListWidgetItem):
        paths = [self.wall.item(i).data(Qt.UserRole) for i in range(self.wall.count())]
        paths = [p for p in paths if p and Path(p).exists()]
        if item.data(Qt.UserRole) not in paths:
            return
        idx = max(0, paths.index(item.data(Qt.UserRole)))
        ImageViewer(paths, idx, self).exec_()

    def _wall_menu(self, pos):
        item = self.wall.itemAt(pos)
        note = self.note
        if not note or note.type != "gallery":
            return
        menu = QMenu()
        if not item:
            if self._readonly:
                return
            add = menu.addAction(glyph("image"), "添加图片…")
            paste = menu.addAction(glyph("paste"), "粘贴图片\tCtrl+V")
            source = QApplication.clipboard().mimeData()
            paste.setEnabled(bool(source and (source.hasImage() or _image_paths(source))))
            action = self.wall.exec_context_menu(menu, self.wall.viewport().mapToGlobal(pos))
            if self.note is note and not self._readonly:
                if action is add:
                    self._pick_images()
                elif action is paste:
                    self._paste_wall_image()
            return

        a_view = menu.addAction(glyph("eye"), "查看大图")
        a_save = menu.addAction(glyph("download"), "图片另存为…")
        a_copy = menu.addAction(glyph("copy"), "复制图片")
        present = Path(item.data(Qt.UserRole)).is_file()
        readable = present and not item.icon().isNull()
        a_view.setEnabled(readable)
        a_save.setEnabled(present)
        a_copy.setEnabled(readable)
        a_remove = None
        if not self._readonly:
            menu.addSeparator()
            a_remove = menu.addAction(glyph("trash"), "移除这张图片")
            a_remove.setProperty("destructive", True)
        index = QPersistentModelIndex(self.wall.indexAt(pos))
        act = self.wall.exec_context_menu(menu, self.wall.viewport().mapToGlobal(pos))
        if not act or not act.isEnabled() or self.note is not note or not index.isValid():
            return
        if act is a_view:
            self._open_viewer(item)
        elif act is a_save:
            self._save_image(item)
        elif act is a_copy:
            self._copy_image(item)
        elif act is a_remove:
            self._remove_images([item])

    def _save_image(self, item: QListWidgetItem):
        src = item.data(Qt.UserRole)
        if not src:
            return
        src = Path(src)
        out, _ = QFileDialog.getSaveFileName(self, "图片另存为", src.name, "图片 (*.png *.jpg *.jpeg *.webp *.gif *.bmp)")
        if not out:
            return
        try:
            shutil.copy2(src, out)
        except OSError as e:
            dlg_error(self, "保存失败", f"写入图片时出错：\n{e}")

    def _copy_image(self, item: QListWidgetItem):
        src = item.data(Qt.UserRole)
        if not src:
            return
        img = QImage(src)
        if img.isNull():
            return
        QApplication.clipboard().setImage(img)

    def _pick_images(self):
        if self._readonly or not self.note:
            return
        note = self.note
        files, _ = QFileDialog.getOpenFileNames(self, "选择图片", "", "图片 (*.png *.jpg *.jpeg *.gif *.webp *.bmp)")
        if files and self.note is note:
            self._add_images_from_files(files)

    def _add_images_from_files(self, files: list) -> bool:
        if self._readonly or not self.note or self.note.type not in ("gallery", "article", "note"):
            return False
        paths = [path for path in map(Path, files) if path.suffix.lower() in IMAGE_EXTS]
        if not paths:
            return False
        imported = []
        try:
            for path in paths:
                imported.append(self.lib.import_attachment(path))
        except OSError:
            self._flash("图片导入失败，请检查文件和保存位置")
        else:
            if self.note.type != "gallery":
                links = [f"![图片](<{rel}>)" for rel in imported]
                self.edit.textCursor().insertText("\n" + "\n".join(links) + "\n")
                self.edit.setFocus()
                return True
            if self._save_gallery(self.note.images + imported):
                return True
        # import_attachment 为本次导入单独创建文件，失败时只回滚这批副本。
        for rel in imported:
            try:
                self.lib.attachment_abspath(rel).unlink(missing_ok=True)
            except OSError:
                pass
        return False

    def _paste_wall_image(self):
        if self._readonly or not self.note or self.note.type != "gallery":
            return
        clipboard = QApplication.clipboard()
        files = _image_paths(clipboard.mimeData())
        if files:
            self._add_images_from_files(files)
        else:
            self._paste_image(clipboard.image())

    def _paste_image(self, image: QImage):
        if self._readonly or not self.note:
            return
        if image.isNull():
            self._flash("剪贴板里没有图片")
            return
        try:
            with tempfile.TemporaryDirectory(prefix="hanlin-paste-") as folder:
                path = Path(folder) / "粘贴.png"
                if not image.save(str(path), "PNG"):
                    self._flash("图片保存失败")
                    return
                if self._add_images_from_files([path]):
                    self._flash("已粘贴图片")
        except OSError:
            self._flash("临时图片处理失败")

    def _remove_selected_images(self):
        self._remove_images(self.wall.selectedItems())

    def _remove_images(self, items):
        if self._readonly or not self.note or self.note.type != "gallery":
            return
        rows = {self.wall.row(item) for item in items}
        if rows:
            self._save_gallery([rel for row, rel in enumerate(self.note.images) if row not in rows])

    def _flash(self, text: str, ms: int = 1200):
        self.feedback.setText(text)
        self.feedback_timer.start(ms)

    # ================= 编辑器操作 =================
    def _wrap(self, left: str, right: str):
        if self._readonly:
            return
        e = self.edit
        c = e.textCursor()
        if c.hasSelection():
            c.insertText(f"{left}{c.selectedText()}{right}")
        else:
            c.insertText(f"{left}{right}")
            c.movePosition(c.Left)
            e.setTextCursor(c)
        e.setFocus()

    def _prefix(self, prefix: str):
        if self._readonly:
            return
        e = self.edit
        c = e.textCursor()
        c.beginEditBlock()
        c.setPosition(c.selectionStart())
        c.movePosition(QTextCursor.StartOfBlock)
        c.insertText(prefix)
        c.endEditBlock()
        e.setFocus()

    @staticmethod
    def _link_destination(value: str) -> str | None:
        url = QUrl.fromUserInput(value)
        scheme = url.scheme()
        if not url.isValid() or scheme not in ("http", "https", "mailto"):
            return None
        if scheme in ("http", "https") and not url.host():
            return None
        if scheme == "mailto" and not url.path():
            return None
        if scheme == "http" and not value.lower().startswith("http://"):
            url.setScheme("https")
        return bytes(url.toEncoded()).decode("ascii")

    def _insert_link(self):
        if self.note is None or self.note.state == "trash" or self.edit.isReadOnly():
            return
        from .dialogs import InputDialog

        cursor = self.edit.textCursor()
        dialog = InputDialog(
            self, "插入链接", "链接地址", placeholder="https://example.com",
            normalize=self._link_destination, invalid_message="请输入网页链接或 mailto 邮件地址。",
        )
        if dialog.exec_() == QDialog.Accepted and dialog.value:
            label = " ".join(cursor.selectedText().splitlines()) or dialog.edit.text().strip()
            label = html.escape(label, quote=False)
            for mark in ("\\", "[", "]", "`", "*", "_"):
                label = label.replace(mark, "\\" + mark)
            cursor.insertText(f"[{label}](<{dialog.value}>)")
            self.edit.setTextCursor(cursor)
            self.edit.setFocus()

    def _open_url(self):

        u = self.url_edit.text().strip()
        if not u:
            return
        if not u.lower().startswith(("http://", "https://")):
            u = "https://" + u
        QDesktopServices.openUrl(QUrl(u))

    def _copy(self, text: str):
        from PyQt5.QtWidgets import QApplication

        QApplication.clipboard().setText(text or "")
        self._flash("已复制")

    # ================= 笔记操作 =================
    def _change_meta(self, kind, value=None):
        if not self.note or self._readonly:
            return
        try:
            apply = self._apply_action or self.lib.apply_note_action
            changed = apply([self.note.id], kind, value)
        except (OSError, VaultError):
            self._flash("操作未能保存，请稍后重试")
            changed = False
        # 置顶按钮和颜色菜单在点击时会先改变勾选状态。保存失败时也按实际状态刷新。
        self.refresh_note_meta()
        if changed and self._apply_action is None:
            self.metaChanged.emit()

    def _toggle_pin(self):
        if self.note:
            self._change_meta("unpin" if self.note.pinned_at else "pin")

    def _set_color(self, color):
        self._change_meta("color", color)

    def _sync_remind(self):
        n = self.note
        if n and n.remind_at:
            self.btn_remind.setText("⏰")
            self.btn_remind.setIcon(glyph("clock", "accent_text"))
            self.btn_remind.setToolTip("提醒：" + human_time(n.remind_at) + "（点击修改）")
        else:
            self.btn_remind.setText("提醒")
            self.btn_remind.setIcon(glyph("clock"))
            self.btn_remind.setToolTip("设置提醒")

    def _on_remind(self):
        if not self.note:
            return
        from .dialogs import ReminderDialog
        from ..store import from_iso, to_iso

        note = self.note
        cur = from_iso(note.remind_at)
        d = ReminderDialog(self, cur, has_reminder=bool(self.note.remind_at))
        if not d.exec_() or self.note is not note or self.lib.notes.get(note.id) is not note:
            return
        if d.cleared:
            self._change_meta("reminder", None)
        elif d.result_when:
            self._change_meta("reminder", to_iso(d.result_when))

    # ================= 预览 =================
    def _on_anchor(self, url: QUrl):
        """预览里的链接：待办方框就地勾选，其余链接交给系统浏览器。"""
        if url.scheme() == "todo":
            try:
                mark = self._todo_marks.get(int(url.path()))
            except (TypeError, ValueError):
                return
            if mark is None:
                return
            # 预览刷新前，编辑器里可能刚刚插入或删除了几行。
            # 只切换仍指向原方框的选区，删除后不能误改顶上来的那一项。
            start = mark.selectionStart()
            block = self.edit.document().findBlock(start)
            match = TASK_RE.match(block.text())
            if match and mark.selectionEnd() == start + 1 and start == block.position() + match.start(2):
                self._toggle_todo(block.blockNumber())
            else:
                self.ensure_preview()
            return
        if url.scheme() in ("http", "https", "mailto"):
            QDesktopServices.openUrl(url)

    def _toggle_todo(self, lineno: int):
        """把正文第 lineno 行的 [ ] / [x] 翻过来（保留撤销栈）。"""
        if (not self.note or self.edit.isReadOnly() or self._readonly
                or not 0 <= lineno < self.edit.blockCount()):
            return
        block = self.edit.document().findBlockByNumber(lineno)
        m = TASK_RE.match(block.text())
        if not m:
            return
        if self._preview_stale and not is_task_line(self.edit.toPlainText(), lineno):
            self.ensure_preview()
            return
        checked = m.group(2).lower() == "x"
        # Qt 的位置按 UTF-16 计数，前面存在 emoji 时也要落到当前行。
        offset = block.position() + m.start(2)
        cur = QTextCursor(self.edit.document())
        cur.setPosition(offset)
        cur.setPosition(offset + 1, QTextCursor.KeepAnchor)
        cur.insertText(" " if checked else "x")
        self._refresh_preview()

    def ensure_preview(self):
        if self._mode != "edit" and self._preview_stale:
            self._refresh_preview()

    def _refresh_preview(self):
        self._preview_timer.stop()
        if not self.note or self.note.type not in ("note", "article"):
            return
        scroll = self.preview.verticalScrollBar()
        position = scroll.value()
        task_marks = {}
        html = render(self.edit.toPlainText(), self.lib.root, task_marks=task_marks)
        self._todo_marks.clear()
        document = self.edit.document()
        for line, column in task_marks.items():
            block = document.findBlockByNumber(line)
            mark = QTextCursor(block)
            mark.setPosition(block.position() + column)
            mark.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor)
            self._todo_marks[line] = mark
        self.preview.setHtml(html)
        self._preview_stale = False
        self._paint_highlight()
        self._refresh_find(self.preview)
        scroll.setValue(position)

    def _paint_highlight(self):
        """用当前主题的底色标出预览里的搜索命中。"""
        term = getattr(self, "_highlight", "")
        if not term:
            self.preview.setExtraSelections([])
            return
        fmt = QTextCharFormat()
        fmt.setBackground(QColor(C["hl_bg"]))
        fmt.setForeground(QColor(C["accent_text"]))
        doc = self.preview.document()
        sels = []
        for word in dict.fromkeys(term.split()):
            cur = QTextCursor(doc)
            while True:
                cur = doc.find(word, cur)
                if cur.isNull():
                    break
                sel = QTextEdit.ExtraSelection()
                sel.cursor = cur
                sel.format = fmt
                sels.append(sel)
        self.preview.setExtraSelections(sels)

    def set_highlight(self, term: str):
        """搜索时把命中词在预览里标出来。"""
        term = (term or "").strip()
        if term == getattr(self, "_highlight", ""):
            return
        self._highlight = term
        if self._preview_stale:
            if self.preview.isVisible():
                self.ensure_preview()
        elif self.note and self.note.type in ("note", "article"):
            self._paint_highlight()

    def set_mode(self, mode: str, *, focus: bool = False):
        previous = self._mode
        self.mode_buttons[mode].setChecked(True)
        self._mode = mode
        self.edit_panel.setVisible(mode != "preview")
        self.preview_panel.setVisible(mode != "edit")
        self.format_tools.setVisible(mode != "preview")
        if mode == "split" and previous != mode:
            self.splitter.setSizes([1, 1])
        if mode == "edit":
            self._preview_timer.stop()
        else:
            self.ensure_preview()
        if not self.find_bar.isHidden():
            target = self._find_target
            if mode != "split":
                target = self.preview if mode == "preview" else self.edit
            switched = target is not self._find_target
            self._set_find_target(target)
            if switched:
                self._find_step(restart=True)
        if focus:
            if previous == "edit" and mode != "edit":
                fade_in(self.preview_panel, FAST, 0.72)
            elif previous == "preview" and mode != "preview":
                fade_in(self.edit_panel, FAST, 0.72)
            self.focus_document()

    def refresh_theme(self):
        """切换浅色/深色后刷新依赖配色表 C 的部件与预览。"""
        self._sync_editor_icons()
        self.refresh_note_meta()
        try:
            self._preview_stale = True
            self.ensure_preview()
        except Exception:
            pass
        if hasattr(self, "wall"):
            self.wall.viewport().update()
        self.update()

    def _apply_readonly(self, ro: bool):
        """保护回收站和读取失败的正文。"""
        self._readonly = ro
        for w in self.findChildren(QWidget):
            if isinstance(w, (QLineEdit, QPlainTextEdit)) and w is not self.find_edit:
                w.setReadOnly(ro)
        self.format_tools.setEnabled(not ro)
        for field in (self.date_type, self.date_year, self.date_month, self.date_day, self.date_lunar):
            field.setEnabled(not ro)
        for button in (self.btn_pin, self.btn_color, self.btn_remind, self.add_images_button):
            button.setEnabled(not ro)
        self.wall.setDragEnabled(not ro)
        self.wall.setAcceptDrops(not ro)
        # 静态图标布局单独关掉了视口的 drop 开关，文件实际落在视口上。
        self.wall.viewport().setAcceptDrops(not ro)
        status = "正文读取异常 · 只读" if self.note.id in self.lib.unreadable else "回收站 · 只读"
        self.save_state.setText(status if ro else "")

    def mark_saved(self):
        self._dirty = False
        self.save_state.setText("已保存")


@lru_cache(maxsize=128)
def _wall_thumbnail(path: Path, version: tuple[int, int, int, int]):
    """Cache finished icons by file revision."""
    return QIcon(rounded_thumbnail(path, 200, 9, inset=1))
