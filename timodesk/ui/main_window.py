"""主窗口，组织笔记库、文档页和全局操作。"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

from PyQt5.QtCore import (
    QEvent,
    QItemSelectionModel,
    QPoint,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
)
from PyQt5.QtGui import QColor, QKeySequence, QPainter
from PyQt5.QtWidgets import (
    QPlainTextEdit,
    QTextBrowser,
    QActionGroup,
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QShortcut,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

import re
import sys

from ..exporter import (
    check_export_destination, export_markdown_note, export_output, note_markdown,
)
from ..secrets import SecretError, current_vault
from ..settings import Settings
from ..store import NOTE_TYPES, TYPE_LABELS, Library, Note, Snapshot
from ..vault import VaultError
from ..undo import Command, UndoStack
from .dialogs import (
    DuplicatesDialog,
    HistoryDialog,
    InputDialog,
    VaultDialog,
    confirm,
    error,
    info,
)
from .editor import NoteEditor
from .hanlin_base import METRICS
from .thumbnails import file_revision
from .theme import C, NOTE_COLORS, apply_theme, color_icon, resolve as resolve_theme
from .title_bar import (
    HTBOTTOM,
    HTBOTTOMLEFT,
    HTBOTTOMRIGHT,
    HTLEFT,
    HTRIGHT,
    HTTOP,
    HTTOPLEFT,
    HTTOPRIGHT,
    RESIZE_BORDER,
    RESIZE_CORNER,
    WINDOW_BORDER,
    WINDOW_RADIUS,
    WM_NCHITTEST,
    TitleBar,
    rounded_outline,
)
from .motion import BASE, SmoothWheel, attach_hover
from .widgets import AutoFadeScrollBar, NoteCardDelegate, NoteList, TopicDelegate, TopicList
from .visuals import Notice, WorkspaceStack, glyph


WM_NCCALCSIZE = 0x0083
GWL_STYLE = -16
WS_THICKFRAME = 0x00040000
SWP_RECALCULATE_FRAME = 0x0037  # NOSIZE | NOMOVE | NOZORDER | NOACTIVATE | FRAMECHANGED


class MainWindow(QMainWindow):
    def __init__(self, lib: Library, parent=None, *, startup=None, silent=False, settings: Settings | None = None):
        super().__init__(parent)
        self.lib = lib
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window | Qt.WindowSystemMenuHint
                            | Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint)
        self.setObjectName("NotesWindow")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.view = ("all", None)  # (kind, topic_id)
        self._pending_save = None
        self._search_buf = ""
        self.setWindowTitle("寒淋笔记")
        self.resize(METRICS["size.workW"], METRICS["size.workH"])
        self.setMinimumSize(METRICS["size.workMinW"], METRICS["size.workMinH"])
        self.tray = None
        self.setAcceptDrops(True)
        self.settings = settings if settings is not None else Settings(self.lib.root)
        self.startup = startup
        self._restore_pending = silent
        self.sort_mode = self.settings.get("sort_mode", "created")
        self.topic_filter = self.settings.get("topic_filter", "active")
        if self.topic_filter not in ("active", "archived", "all"):
            self.topic_filter = "active"
        self.undo_stack = UndoStack(self.lib)
        self._undo_guard = False
        self._quitting = False
        self._build_ui()
        self._sync_sort_menu()
        self._restore_geometry()
        self._build_shortcuts()
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(700)
        self._save_timer.timeout.connect(self._flush_save)
        self._remind_timer = QTimer(self)
        self._remind_timer.setInterval(30_000)
        self._remind_timer.timeout.connect(self._check_reminders)
        self._remind_timer.start()
        QTimer.singleShot(1500, self._check_reminders)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(220)
        self._search_timer.timeout.connect(self._apply_search)
        if not self._restore_pending:
            self._restore_view()
        from ..autosync import AutoSync

        self.autosync = AutoSync(self, self.settings, self.lib)
        self.autosync.start()

    # ---------------- 工作台 ----------------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(WINDOW_BORDER, WINDOW_BORDER, WINDOW_BORDER, WINDOW_RADIUS)
        outer.setSpacing(0)
        self.title_bar = TitleBar(self, self._build_commands())
        outer.addWidget(self.title_bar)

        workbench = QWidget(objectName="Workbench")
        workbench.setAttribute(Qt.WA_StyledBackground, True)
        layout = QHBoxLayout(workbench)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.navigation_rail = self._build_navigation()
        layout.addWidget(self.navigation_rail)
        self.workspace = WorkspaceStack()
        self.library_page = self._build_library_page()
        self.document_page = self._build_document_page()
        self.workspace.addWidget(self.library_page)
        self.workspace.addWidget(self.document_page)
        layout.addWidget(self.workspace, 1)
        outer.addWidget(workbench, 1)

        self.statusBar().hide()
        self.notice = Notice(central)
        self._sync_chrome_icons()

    def _build_commands(self):
        commands = QWidget(objectName="Commands")
        row = QHBoxLayout(commands)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self._search_composing = False
        self.search = QLineEdit(objectName="Search")
        self.search.setAccessibleName("全库搜索")
        self.search.setPlaceholderText("搜索笔记    Ctrl+F")
        self.search.setFixedHeight(METRICS["size.buttonH"])
        self.search.setMinimumWidth(METRICS["size.searchMin"])
        self.search.setMaximumWidth(METRICS["size.searchMax"])
        self._search_action = self.search.addAction(glyph("search"), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search_changed)
        self.search.returnPressed.connect(self._open_search_result)
        self.search.installEventFilter(self)
        row.addWidget(self.search, 1)
        row.addStretch(1)

        self.btn_new_note = QPushButton("新建笔记", objectName="NewNoteBtn")
        self.btn_new_note.setFixedHeight(METRICS["size.buttonH"])
        self.btn_new_note.setToolTip("新建便签（Ctrl+N）")
        self.btn_new_note.clicked.connect(lambda: self.new_note("note"))
        row.addWidget(self.btn_new_note)
        self.btn_new_type = QToolButton(objectName="NewTypeBtn")
        self.btn_new_type.setFixedSize(32, METRICS["size.buttonH"])
        self.btn_new_type.setToolTip("选择笔记类型")
        self.btn_new_type.setAccessibleName("选择笔记类型")
        self.btn_new_type.setPopupMode(QToolButton.InstantPopup)
        self.type_menu = QMenu(self)
        for kind in NOTE_TYPES:
            action = self.type_menu.addAction(TYPE_LABELS[kind], lambda _=False, k=kind: self.new_note(k))
            action.setData(kind)
        self.btn_new_type.setMenu(self.type_menu)
        row.addWidget(self.btn_new_type)
        return commands

    def _build_navigation(self):
        rail = QFrame(objectName="NavigationRail")
        rail.setFixedWidth(METRICS["size.rail"])
        rail.setAttribute(Qt.WA_StyledBackground, True)
        column = QVBoxLayout(rail)
        column.setContentsMargins(14, 24, 14, 14)
        column.setSpacing(8)
        label = QLabel("资料库", objectName="RailLabel")
        column.addWidget(label)
        self.nav = QListWidget(objectName="NavList")
        self.nav.setAccessibleName("资料库导航")
        self.nav.setFrameShape(QListWidget.NoFrame)
        self.nav.setMouseTracking(True)
        self.nav.setFixedHeight(46)
        self.nav.setIconSize(QSize(16, 16))
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        item = QListWidgetItem("全部笔记")
        item.setData(Qt.UserRole, "all")
        item.setSizeHint(QSize(0, 38))
        self.nav.addItem(item)
        self.nav.currentRowChanged.connect(self._on_nav_changed)
        self.nav.itemClicked.connect(lambda _: self._show_library())
        column.addWidget(self.nav)
        column.addSpacing(17)

        topics_header = QHBoxLayout()
        topics_header.setSpacing(2)
        topics_header.addWidget(QLabel("主题", objectName="RailLabel"))
        topics_header.addStretch()
        self.btn_topic_sort = QToolButton(objectName="RailIcon")
        self.btn_topic_sort.setToolTip("主题排序与显示范围")
        self.btn_topic_sort.setAccessibleName("主题排序与显示范围")
        self.btn_topic_sort.clicked.connect(lambda: self._show_topic_sort(self.btn_topic_sort))
        topics_header.addWidget(self.btn_topic_sort)
        self.btn_finish_topic_sort = QToolButton(objectName="RailIcon", text="完成")
        self.btn_finish_topic_sort.setToolTip("拖动或用 Alt+↑、Alt+↓ 移动主题，按 Esc 完成排序")
        self.btn_finish_topic_sort.clicked.connect(lambda: self._set_manual_topic_sort(False))
        self.btn_finish_topic_sort.hide()
        topics_header.addWidget(self.btn_finish_topic_sort)
        self.btn_add_topic = QToolButton(objectName="RailIcon")
        self.btn_add_topic.setToolTip("新建主题（Ctrl+Shift+N）")
        self.btn_add_topic.setAccessibleName("新建主题")
        self.btn_add_topic.clicked.connect(self.new_topic)
        topics_header.addWidget(self.btn_add_topic)
        column.addLayout(topics_header)

        self.topic_list = TopicList(objectName="TopicList")
        self.topic_list.setAccessibleName("笔记主题")
        self.topic_list.setAccessibleDescription("按 Shift+F10 打开主题菜单")
        self.topic_list.setVerticalScrollBar(AutoFadeScrollBar(Qt.Vertical, self.topic_list))
        self.topic_list.setItemDelegate(TopicDelegate(self.lib, self.topic_list))
        self.topic_list.setFrameShape(QListWidget.NoFrame)
        self.topic_list.setDefaultDropAction(Qt.MoveAction)
        self.topic_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.topic_list.customContextMenuRequested.connect(self._topic_menu)
        attach_hover(self.topic_list)
        self.topic_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self._topic_wheel = SmoothWheel(self.topic_list)
        self.topic_list.currentRowChanged.connect(self._on_topic_changed)
        self.topic_list.itemClicked.connect(lambda _: self._show_library())
        self.topic_list.notesDropped.connect(self._on_notes_dropped)
        self.topic_list.topicMoved.connect(self._move_visible_topic)
        self.topic_list.reorderFinished.connect(lambda: self._set_manual_topic_sort(False))
        column.addWidget(self.topic_list, 1)

        footer = QFrame(objectName="RailFooter")
        foot = QVBoxLayout(footer)
        foot.setContentsMargins(0, 8, 0, 0)
        foot.setSpacing(3)
        corner = QHBoxLayout()
        corner.setContentsMargins(9, 0, 9, 4)
        corner.setSpacing(10)
        self.btn_archived = QToolButton(objectName="CornerLink")
        self.btn_archived.setText("归档")
        self.btn_archived.setCheckable(True)
        self.btn_archived.setCursor(Qt.PointingHandCursor)
        self.btn_archived.setToolTip("列出所有归档笔记")
        self.btn_archived.clicked.connect(lambda: self.select_nav("archived"))
        self.btn_trash = QToolButton(objectName="CornerLink")
        self.btn_trash.setText("回收站")
        self.btn_trash.setCheckable(True)
        self.btn_trash.setCursor(Qt.PointingHandCursor)
        self.btn_trash.setToolTip("列出回收站里的笔记")
        self.btn_trash.clicked.connect(lambda: self.select_nav("trash"))
        corner.addWidget(self.btn_archived)
        corner.addWidget(self.btn_trash)
        corner.addStretch()
        foot.addLayout(corner)
        self.btn_data = QToolButton(objectName="DataButton")
        self.btn_data.setText("数据与设置")
        self.btn_data.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_data.setPopupMode(QToolButton.InstantPopup)
        self.btn_data.setMenu(self._build_data_menu())
        foot.addWidget(self.btn_data)
        self.total_label = QLabel(objectName="TotalLabel")
        foot.addWidget(self.total_label)
        column.addWidget(footer)
        return rail

    def _wait_cursor(self):
        from contextlib import contextmanager

        @contextmanager
        def _scope():
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                yield
            finally:
                QApplication.restoreOverrideCursor()

        return _scope()

    def data_vault_settings(self):
        """整库加密：把索引和正文都换成密文，或者关掉。"""
        from ..vault import Vault as DataVault

        data_vault = DataVault(self.lib.root)
        if data_vault.enabled():
            if not confirm(
                self,
                "关闭整库加密",
                "关掉之后 library.json 和所有笔记正文会重新变回明文，"
                "任何能打开数据目录的程序都读得到。\n\n确定要关闭吗？",
                ok_text="关闭加密",
                danger=True,
            ):
                return
            try:
                with self._wait_cursor():
                    data_vault.forget()
            except VaultError as exc:
                error(self, "关闭失败", f"{exc}")
                return
            info(self, "已关闭", "数据已经还原成明文。想再加密随时可以重新开启。")
            return

        if not confirm(
            self,
            "开启整库加密",
            "开启后 library.json、笔记正文、历史版本都会变成密文，"
            "只有输入整库密码才能打开这个库。\n\n"
            "这个密码和「账号密码保护」里的解析密码是两回事：整库密码保护全部笔记，\n"
            "解析密码只管账号笔记里的那几串密码。"
            
            "附件（图片等）不加密，仍可在文件夹里直接打开。\n"
            "请记牢这个密码：忘了就再也打不开自己的笔记。",
            ok_text="继续",
        ):
            return
        first = InputDialog(
            self, "设置整库密码", "整库密码", placeholder="至少 8 位，忘了打不开笔记", password=True
        )
        if first.exec_() != QDialog.Accepted:
            return
        second = InputDialog(self, "再输一次", "整库密码", placeholder="再输一次确认", password=True)
        if second.exec_() != QDialog.Accepted:
            return
        if first.value != second.value:
            error(self, "两次不一样", "两次输入的整库密码不一致，没有改动数据。")
            return
        try:
            with self._wait_cursor():
                count = data_vault.init(first.value or "")
        except VaultError as exc:
            error(self, "加密失败", f"{exc}")
            return
        info(
            self,
            "已开启整库加密",
            f"{count} 个文件已经加密。下次启动要先输入整库密码才能打开。",
        )

    def reset_vault(self):
        """忘了解析密码：清掉已加密的密码，重新设一个新口令。"""
        vault = current_vault()
        if vault is None:
            error(self, "密码模块没准备好", "重启程序再试。")
            return
        if not vault.enabled:
            info(self, "还没设过解析密码", "先用「账号密码保护…」设一个。")
            return
        sealed = self.lib.sealed_password_count()
        if not sealed:
            if not confirm(
                self,
                "重置解析密码",
                "库里没有需要解开的密码。重置只会清掉记录，之后可以设一个新口令。继续？",
            ):
                return
        else:
            if not confirm(
                self,
                "重置解析密码",
                f"这会清空 {sealed} 条已加密的密码，而且清掉之后再也找不回来"
                "（笔记正文、账号名、备注都不受影响）。只有在忘记解析密码时才该这么做。继续吗？",
                ok_text="清空并重设",
                danger=True,
            ):
                return

        vault.forget()
        dropped = self.lib.drop_sealed_passwords()
        self._reload_notes()

        dlg = VaultDialog(
            self,
            vault,
            VaultDialog.MODE_CREATE,
            reason="已经清掉旧口令。设一个新的解析密码，之后查看账号密码时要用它。",
        )
        if dlg.exec_() != QDialog.Accepted:
            info(
                self,
                "解析密码已清掉",
                f"清掉了 {dropped} 条密码，暂时没有口令保护。回到「账号密码保护…」可以再设。",
            )
            return
        self.lib.seal_passwords(vault)
        info(self, "已重新设置", f"清掉 {dropped} 条旧密码，新的解析密码已经生效。")

    def vault_settings(self):
        """解析密码：首次设置，或修改（修改会把已有密文一起重新加密）。"""
        vault = current_vault()
        if vault is None:
            error(self, "密码模块没准备好", "重启程序再试。")
            return

        if not vault.enabled:
            dlg = VaultDialog(
                self,
                vault,
                VaultDialog.MODE_CREATE,
                reason="设一个解析密码，之后查看账号密码时要输入它。"
                "它只管账号笔记里的那几串密码；要连正文一起加密，用「整库加密」。",
            )
            if dlg.exec_() != QDialog.Accepted:
                return
            changed = self.lib.seal_passwords(vault)
            if changed:
                self._reload_notes()
                info(self, "已经加密", f"{changed} 条账号密码改成密文保存了。")
            else:
                info(self, "已保存", "解析密码已设置。")
            return

        sealed = self.lib.sealed_password_count()
        plaintext = self.lib.plaintext_password_count()
        reason = "改解析密码。改之前要先输一次当前的。"
        if sealed:
            reason += f"\n库里 {sealed} 条密码会用新密码重新加密，不会丢。"
        if plaintext:
            reason += f"\n另有 {plaintext} 条还是明文，会一并加密。"

        dlg = VaultDialog(self, vault, VaultDialog.MODE_CHANGE, reason=reason)
        if dlg.exec_() != QDialog.Accepted:
            return

        try:
            with self._wait_cursor():
                count = self.lib.rekey_passwords(vault, dlg.old_password, dlg.new_password)
        except SecretError as exc:
            error(self, "没改成", str(exc))
            return

        self._reload_notes()
        if count:
            info(self, "已保存", f"解析密码已更新，{count} 条密码重新加密了。")
        else:
            info(self, "已保存", "解析密码已更新。")

    def _build_data_menu(self):
        menu = QMenu(self)
        self._undo_menu = menu
        self._data_icons = {}

        def command(parent, name, title, callback):
            action = parent.addAction(title, callback)
            self._data_icons[action] = name
            return action

        self.act_undo = command(menu, "undo", "撤销\tCtrl+Z", self.undo)
        self.act_redo = command(menu, "redo", "重做\tCtrl+Shift+Z", self.redo)
        menu.aboutToShow.connect(self._sync_undo_actions)
        menu.addSeparator()
        command(menu, "folder", "打开数据文件夹", self.open_data_dir)
        command(menu, "restore", "备份与恢复…", self.backup_dialog)
        command(menu, "lock", "账号密码保护…", self.vault_settings)
        command(menu, "unlock", "重置解析密码（忘记口令时用）…", self.reset_vault)
        command(menu, "lock", "整库加密…", self.data_vault_settings)
        menu.addSeparator()
        maintenance = menu.addMenu("整理数据")
        self._data_icons[maintenance.menuAction()] = "layout"
        command(maintenance, "folder", "已删除的主题…", self.trash_topics_dialog)
        command(maintenance, "trash", "清空回收站…", self.empty_trash)
        command(maintenance, "image", "清理未使用的图片…", self.clean_attachments)
        command(maintenance, "done", "检查数据完整性…", self.audit_data)
        command(maintenance, "search", "查找重复笔记…", self.dedupe_dialog)
        appearance = menu.addMenu("外观")
        self._data_icons[appearance.menuAction()] = "palette"
        self._theme_group = QActionGroup(self)
        self._theme_group.setExclusive(True)
        current = self.settings.get("theme_mode", "light")
        for key, caption in (("light", "浅色"), ("dark", "深色"), ("system", "跟随系统")):
            action = appearance.addAction(caption)
            action.setCheckable(True)
            action.setChecked(current == key)
            action.setData(key)
            action.triggered.connect(lambda _=False, k=key: self.set_theme(k))
            self._theme_group.addAction(action)
        command(menu, "settings", "设置…", self.open_settings)
        menu.addSeparator()
        command(menu, "info", "关于寒淋笔记", lambda: self.open_settings(3))
        return menu

    def _sync_undo_actions(self):
        """菜单弹出前更新「撤销 / 重做」的文案与可用状态。"""
        label = self.undo_stack.undo_label()
        self.act_undo.setText(f"撤销 {label}\tCtrl+Z" if label else "撤销\tCtrl+Z")
        self.act_undo.setEnabled(bool(label))
        rlabel = self.undo_stack.redo_label()
        self.act_redo.setText(f"重做 {rlabel}\tCtrl+Shift+Z" if rlabel else "重做\tCtrl+Shift+Z")
        self.act_redo.setEnabled(bool(rlabel))

    def _build_library_page(self):
        page = QWidget(objectName="LibraryPage")
        page.setAttribute(Qt.WA_StyledBackground, True)
        panel = QVBoxLayout(page)
        panel.setContentsMargins(30, 31, 25, 14)
        panel.setSpacing(16)
        header = QFrame(objectName="CollectionHeader")
        bar = QHBoxLayout(header)
        bar.setContentsMargins(5, 0, 4, 16)
        bar.setSpacing(8)
        title = QWidget()
        title_area = QVBoxLayout(title)
        title_area.setContentsMargins(0, 0, 0, 0)
        title_area.setSpacing(3)
        self.header_label = QLabel("全部笔记", objectName="CollectionTitle")
        self.header_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.header_label.setTextFormat(Qt.PlainText)
        title_area.addWidget(self.header_label)
        self.count_label = QLabel(objectName="CollectionCount")
        title_area.addWidget(self.count_label)
        bar.addWidget(title, 1)

        self.batch_button = QToolButton(objectName="CollectionControl")
        self.batch_button.setToolTip("批量移动、归档、置顶或删除")
        self.batch_button.clicked.connect(self._show_batch_actions)
        self.batch_button.hide()
        bar.addWidget(self.batch_button, alignment=Qt.AlignBottom)
        self.selection_button = QToolButton(objectName="CollectionControl")
        self.selection_button.setText("选择")
        self.selection_button.setCheckable(True)
        self.selection_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.selection_button.setToolTip("多选笔记后批量整理，也可用 Ctrl 或 Shift 点选")
        self.selection_button.toggled.connect(self._toggle_selection_mode)
        bar.addWidget(self.selection_button, alignment=Qt.AlignBottom)

        self.btn_sort = QToolButton(objectName="CollectionControl")
        self.btn_sort.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_sort.setPopupMode(QToolButton.InstantPopup)
        self.sort_menu = QMenu(self)
        sort_group = QActionGroup(self.sort_menu)
        sort_group.setExclusive(True)
        for key, caption in (("updated", "最近更新"), ("created", "最近创建"), ("title", "标题")):
            action = self.sort_menu.addAction(caption)
            sort_group.addAction(action)
            action.setCheckable(True)
            action.setData(key)
            action.triggered.connect(lambda _=False, k=key: self.set_sort(k))
        self.btn_sort.setMenu(self.sort_menu)
        bar.addWidget(self.btn_sort, alignment=Qt.AlignBottom)
        panel.addWidget(header)

        self.note_list = NoteList(objectName="NoteGrid")
        self.note_list.setAccessibleName("笔记卡片")
        self.note_list.setAccessibleDescription("按 Shift+F10 打开笔记菜单")
        self.note_list.setVerticalScrollBar(AutoFadeScrollBar(Qt.Vertical, self.note_list))
        self.note_list.setItemDelegate(NoteCardDelegate(self.lib, self.note_list))
        self.note_list.setFrameShape(QListWidget.NoFrame)
        self.note_list.setMouseTracking(True)
        attach_hover(self.note_list)
        self.note_list.setViewMode(QListView.IconMode)
        self.note_list.setMovement(QListView.Static)
        self.note_list.setResizeMode(QListView.Adjust)
        self.note_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self._note_wheel = SmoothWheel(self.note_list, wheel_scale=0.65, wheel_duration=METRICS["motion.move"])
        self._pending_reveal = None
        self.note_list.verticalScrollBar().rangeChanged.connect(self._reveal_pending_card, Qt.QueuedConnection)
        self.note_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.note_list.setUniformItemSizes(True)
        self.note_list.setLayoutMode(QListView.Batched)
        self.note_list.setBatchSize(80)
        self.note_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.note_list.setDragEnabled(True)
        self.note_list.setDragDropMode(QListWidget.DragOnly)
        self.note_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.note_list.customContextMenuRequested.connect(self._note_menu)
        self.note_list.currentRowChanged.connect(self._on_note_changed)
        self.note_list.itemSelectionChanged.connect(self._sync_batch_actions)
        self.note_list.installEventFilter(self)
        self.note_list.openRequested.connect(self._open_grid_note)
        self.note_list.deleteRequested.connect(self._on_notes_delete_key)
        panel.addWidget(self.note_list, 1)

        self.library_empty = QWidget()
        empty_layout = QVBoxLayout(self.library_empty)
        empty_layout.setAlignment(Qt.AlignCenter)
        empty_layout.setSpacing(14)
        self.empty_icon = QLabel(objectName="LibraryEmptyIcon")
        self.empty_icon.setFixedSize(58, 58)
        self.empty_icon.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(self.empty_icon, alignment=Qt.AlignCenter)
        self.list_empty = QLabel(objectName="ListEmpty")
        self.list_empty.setAlignment(Qt.AlignCenter)
        self.list_empty.setWordWrap(True)
        self.list_empty.setTextFormat(Qt.PlainText)
        empty_layout.addWidget(self.list_empty)
        self.empty_create = QPushButton("新建笔记", objectName="Primary")
        self.empty_create.clicked.connect(lambda: self.new_note())
        empty_layout.addWidget(self.empty_create, alignment=Qt.AlignCenter)
        self.library_empty.hide()
        panel.addWidget(self.library_empty, 1)
        return page

    def _build_document_page(self):
        page = QWidget(objectName="DocumentPage")
        page.setAttribute(Qt.WA_StyledBackground, True)
        column = QVBoxLayout(page)
        column.setContentsMargins(30, 15, 29, 18)
        column.setSpacing(11)
        crumbs = QHBoxLayout()
        crumbs.setContentsMargins(0, 0, 0, 0)
        crumbs.setSpacing(12)
        self.back_button = QToolButton(objectName="BackToLibrary")
        self.back_button.setText("笔记库")
        self.back_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.back_button.setToolTip("返回笔记库（Alt+←）")
        self.back_button.clicked.connect(lambda: self._show_library(focus=True))
        crumbs.addWidget(self.back_button)
        self.document_topic = QLabel(objectName="DocumentTopic")
        self.document_topic.setTextFormat(Qt.PlainText)
        self.document_topic.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        crumbs.addWidget(self.document_topic, 1)
        column.addLayout(crumbs)

        self.editor = NoteEditor(self.lib, apply_action=self._bulk_apply)
        self.editor.find_shortcut.setEnabled(False)
        self.editor.contentChanged.connect(self._on_content_changed)
        self.editor.metaChanged.connect(self._on_meta_changed)
        self.editor.requestNewNote.connect(self.new_note)
        self.editor.actionsRequested.connect(self._show_document_actions)
        column.addWidget(self.editor, 1)
        self.editor.hook_window(self)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        return scroll

    def _sync_chrome_icons(self):
        self._search_action.setIcon(glyph("search"))
        self.btn_new_note.setIcon(glyph("add", "on_accent"))
        self.btn_new_type.setIcon(glyph("chevron", "on_accent"))
        self.btn_add_topic.setIcon(glyph("add"))
        self.btn_topic_sort.setIcon(glyph("sort"))
        self.btn_sort.setIcon(glyph("sort"))
        self.selection_button.setIcon(glyph("select"))
        self.back_button.setIcon(glyph("back"))
        self.btn_data.setIcon(glyph("settings"))
        for action, name in self._data_icons.items():
            action.setIcon(glyph(name))
        for action in self.type_menu.actions():
            action.setIcon(glyph(action.data()))
        for row in range(self.nav.count()):
            item = self.nav.item(row)
            item.setIcon(glyph(item.data(Qt.UserRole)))
        self._sync_empty_icon()

    def _sync_empty_icon(self):
        icon = "search" if self._search_buf else self.view[0]
        self.empty_icon.setPixmap(glyph(icon if icon != "topic" else "folder", "accent_text").pixmap(26))

    def _open_grid_note(self, item):
        note = self.lib.notes.get(item.data(Qt.UserRole)) if item is not None else None
        if note is None or not self.save_now():
            return
        if self.search.text().strip() != self._search_buf:
            # Refreshing destroys the old QListWidgetItem. Only the original note can be opened.
            if not self._apply_search(select_id=note.id) or self.editor.note is not note:
                self.search.setFocus()
                return
        if self.editor.note is not note:
            self.editor.set_note(note, focus=False)
        self._open_document()

    def _open_document(self, *, animate=True, focus=True):
        note = self.editor.note
        if note is None:
            return
        self._sync_document_topic(note)
        self.editor.ensure_preview()
        self.workspace.open_page(self.document_page, 1, animate=animate)
        if focus:
            self.editor.focus_document()

    def _sync_document_topic(self, note):
        topic = self.lib.topics.get(note.topic_id)
        self.document_topic.setText("回收站" if note.state == "trash" else topic.name if topic else "")

    def _show_library(self, *, focus=False) -> bool:
        if self.workspace.currentWidget() is self.document_page:
            if not self.save_now():
                return False
            self.workspace.open_page(self.library_page, -1)
        if focus:
            self._focus_library()
        return True

    def _focus_library(self):
        if self.note_list.count():
            self.note_list.setFocus()
            return
        # 空库聚焦未选中的导航列表时，Qt 会自动选择首行并切回“全部笔记”。
        entrances = {"topic": self.topic_list, "archived": self.btn_archived, "trash": self.btn_trash}
        entrances.get(self.view[0], self.nav).setFocus()

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.search:
            if event.type() == QEvent.InputMethod:
                self._search_composing = bool(event.preeditString())
            elif event.type() == QEvent.FocusOut:
                self._search_composing = False
            elif event.type() == QEvent.KeyPress and not self._search_composing and not event.modifiers():
                if event.key() in (Qt.Key_Up, Qt.Key_Down):
                    self._focus_result(last=event.key() == Qt.Key_Up)
                    return True
                if event.key() == Qt.Key_Escape:
                    self._reset_search()
                    return True
        elif watched is self.note_list and self._search_buf and event.type() == QEvent.KeyPress and not event.modifiers():
            if event.key() == Qt.Key_Up and self.note_list.currentRow() == 0:
                self._focus_search()
                return True
            if event.key() == Qt.Key_Escape:
                self._reset_search()
                return True
        return super().eventFilter(watched, event)

    def _focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def _focus_result(self, *, last=False):
        if not self._show_library():
            return
        if self.search.text().strip() != self._search_buf and not self._apply_search(last=last):
            return
        count = self.note_list.count()
        if not count:
            return
        row = count - 1 if last else 0
        if self.note_list.currentRow() != row:
            self._set_grid_row(row)
        self.note_list.setFocus()
        self._smooth_scroll_to(row, ms=0)

    def _set_grid_row(self, row):
        if self.selection_button.isChecked() or len(self.note_list.selectedItems()) > 1:
            self.note_list.setCurrentRow(row, QItemSelectionModel.NoUpdate)
        else:
            self.note_list.setCurrentRow(row)

    def _open_search_result(self):
        if self._search_composing or not self.search.text().strip():
            return
        if self.selection_button.isChecked():
            self._focus_result()
            return
        if self.search.text().strip() != self._search_buf and not self._apply_search():
            return
        self._open_grid_note(self.note_list.currentItem())

    def _reset_search(self):
        self._clear_search(focus=True)

    def _toggle_selection_mode(self, selecting):
        self.note_list.open_on_click = not selecting
        self.note_list.setSelectionMode(QListWidget.MultiSelection if selecting else QListWidget.ExtendedSelection)
        self.selection_button.setText("完成选择" if selecting else "选择")
        self.note_list.clearSelection()
        self._sync_batch_actions()
        self.note_list.setFocus()

    def _sync_batch_actions(self):
        count = len(self.note_list.selectedItems())
        self.batch_button.setText(f"{count} 条已选")
        selecting = count > 1 or self.selection_button.isChecked()
        self.batch_button.setVisible(selecting and count > 0)
        delegate = self.note_list.itemDelegate()
        if delegate.show_checks != selecting:
            delegate.show_checks = selecting
            self.note_list.viewport().update()

    def _show_batch_actions(self):
        pos = self.batch_button.mapToGlobal(QPoint(0, self.batch_button.height()))
        self._bulk_menu_at(pos, self.note_list.selectedItems())

    def _show_document_actions(self):
        if self.editor.note is None:
            return
        button = self.editor.btn_more
        self._show_note_actions(self.editor.note, button.mapToGlobal(QPoint(0, button.height())))

    def _build_shortcuts(self):
        for seq, fn in [
            ("Ctrl+N", self.new_note),
            ("Ctrl+Shift+N", self.new_topic),
            ("Ctrl+F", self._find_in_context),
            ("Ctrl+Shift+F", self._focus_search),
            ("Ctrl+S", self.save_now),
            ("Ctrl+E", self._toggle_preview),
            ("Ctrl+Shift+E", self._show_edit_mode),
            ("Ctrl+,", self.open_settings),
            ("Alt+Left", lambda: self._show_library(focus=True)),
        ]:
            QShortcut(QKeySequence(seq), self, fn)
        for seq in ("Ctrl+Z",):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(self.undo)
        for seq in ("Ctrl+Shift+Z", "Ctrl+Y"):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(self.redo)

    # ---------------- 撤销 / 重做 ----------------
    @contextmanager
    def undoable(self, label: str, *, note_ids=(), topic_ids=(), state_keys=()):
        """把一次写操作包成可撤销的。

        yield 出来的是「本次新建出来的对象」容器（`.notes` / `.topics` 两个集合），
        操作里新建的笔记或主题塞进去，撤销时才知道该把它们也删掉。
        `_undo_guard` 打开时整段跳过记录。
        """
        if self._undo_guard:
            yield SimpleNamespace(notes=set(), topics=set())
            return
        ids_n = set(note_ids)
        ids_t = set(topic_ids)
        before = self.lib.snapshot(ids_n, ids_t)
        before_state = self._state_of(state_keys)
        scope = SimpleNamespace(notes=set(), topics=set())
        try:
            yield scope
        finally:
            ids_n |= scope.notes
            ids_t |= scope.topics
            after = self.lib.snapshot(ids_n, ids_t)
            self.undo_stack.push(
                Command(
                    label=label,
                    before=before,
                    after=after,
                    before_state=before_state,
                    after_state=self._state_of(state_keys),
                    on_change=self._after_undo_change,
                )
            )

    def _state_of(self, keys) -> dict:
        out = {}
        for key in keys:
            if key == "sort_mode":
                out[key] = self.sort_mode
            elif key == "selection":
                selected = self.note_list.selectedItems()
                selecting = self.selection_button.isChecked()
                if not selecting and len(selected) < 2:
                    continue
                item = self.note_list.currentItem()
                out[key] = {
                    "view": self.view,
                    "query": self._search_buf,
                    "selecting": selecting,
                    "current": item.data(Qt.UserRole) if item else None,
                    "checked": {i.data(Qt.UserRole) for i in selected},
                }
        return out

    def _after_undo_change(self, state: dict, restored: Snapshot):
        """数据回滚之后让界面跟上：重新排列表、必要时切回列表页。"""
        self._pending_save = None
        if "sort_mode" in state and state["sort_mode"] != self.sort_mode:
            self._apply_sort(state["sort_mode"])
            return
        self.refresh_topics()
        if self.view[0] == "topic" and not self._topic_visible(self.lib.topics.get(self.view[1])):
            self.select_nav("all")
            return
        current = self.editor.note
        if current is not None and current.id not in self.lib.notes:
            self.editor.set_note(None)
            self._show_library()
        # 移出视图后 Qt 会清除选择。仅在原列表仍为空选区时恢复，保留用户后续的选择。
        selection = state.get("selection")
        restore_checks = None
        if (selection and current is None and self.selection_button.isChecked() == selection["selecting"]
                and self.view == selection["view"] and self._search_buf == selection["query"]
                and not self.note_list.selectedItems()):
            current = self.lib.notes.get(selection["current"])
            restore_checks = selection["checked"]
        self._reload_notes(select_id=current.id if current else None, preserve_scroll=True,
                           restore_checks=restore_checks)
        if current is not None and self.editor.note is current:
            fields = restored.notes.get(current.id, {})
            editor_fields = {"title", "type", "url", "description", "images", "date", "account", "password", "remark"}
            if current.id in restored.contents or editor_fields.intersection(fields):
                on_grid = self.workspace.currentWidget() is self.library_page
                self.editor.set_note(current, focus=False, defer_preview=on_grid)

    def undo(self):
        return self._run_undo("撤销", self.undo_stack.undo)

    def redo(self):
        return self._run_undo("重做", self.undo_stack.redo)

    def _run_undo(self, action, apply):
        if not self.save_now():
            return None
        previous_sort = self.sort_mode
        try:
            label = apply()
        except (OSError, VaultError, UnicodeError):
            self._toast(f"{action}失败，请检查笔记目录和文件状态后重试", 6000)
            return None
        # 此时撤销栈已前进。偏好写入失败时，当前窗口仍应显示对应的排序结果。
        if self.sort_mode != previous_sort:
            try:
                self.settings.set("sort_mode", self.sort_mode)
            except OSError:
                self._toast(f"已{action}排序，排序偏好未能保存", 6000)
                return label
        self._toast(f"已{action}：{label}" if label else f"没有可以{action}的操作")
        return label

    # ---------------- 视图记忆 ----------------
    def _restore_view(self):
        """打开时回到上次的视图和笔记；记录失效就退回「全部笔记」。"""
        raw = self.settings.get("last_view") or {}
        kind = raw.get("kind") if isinstance(raw, dict) else None
        topic_id = raw.get("topic") if isinstance(raw, dict) else None
        last_note = self.settings.get("last_note") or None

        topic = self.lib.topics.get(topic_id) if isinstance(topic_id, str) else None
        if kind == "topic" and self._topic_visible(topic):
            self.view = ("topic", topic_id)
            row = -1
        else:
            kind = kind if kind in ("all", "archived", "trash") else "all"
            self.view = (kind, None)
            row = 0 if kind == "all" else -1
        self.refresh_topics()
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(row)
        self.nav.blockSignals(False)
        self._sync_corner()
        self._reload_notes(select_id=last_note)
        if self.settings.get("last_document") and self.editor.note is not None:
            self._open_document(animate=False, focus=False)

    def _save_view(self):
        kind, topic_id = self.view
        try:
            note = getattr(self.editor, "note", None)
            self.settings.update({
                "last_view": {"kind": kind, "topic": topic_id or ""},
                "last_note": note.id if note else "",
                "last_document": self.workspace.currentWidget() is self.document_page,
            })
        except Exception:
            pass

    # ---------------- 侧栏 ----------------
    def _topic_visible(self, topic) -> bool:
        return topic is not None and topic.state != "trash" and self.topic_filter in ("all", topic.state)

    def _select_topic_row(self, topic_id):
        row = -1
        if topic_id:
            for index in range(self.topic_list.count()):
                if self.topic_list.item(index).data(Qt.UserRole).id == topic_id:
                    row = index
                    break
        with QSignalBlocker(self.topic_list):
            self.topic_list.setCurrentRow(row)

    def refresh_topics(self):
        current = self.view[1]
        if self.topic_list.reordering and self.topic_list.currentItem():
            current = self.topic_list.currentItem().data(Qt.UserRole).id
        self.topic_list.cancel_reorder()
        self.topic_list.blockSignals(True)
        self.topic_list.clear()
        topics = [t for t in self.lib.topics.values() if self._topic_visible(t)]
        topics.sort(key=lambda t: (t.order, t.created_at))
        active_counts = self.lib.note_counts("active")
        archived_counts = self.lib.note_counts("archived")
        counts = {t.id: (archived_counts if t.state == "archived" else active_counts).get(t.id, 0) for t in topics}
        dlg = self.topic_list.itemDelegate()
        if dlg is not None:
            dlg.counts = counts
        for t in topics:
            it = QListWidgetItem(t.name)
            it.setData(Qt.UserRole, t)
            status = " · 已归档" if t.state == "archived" else ""
            it.setToolTip(f"{t.name} · {counts.get(t.id, 0)} 条{status}")
            it.setData(Qt.AccessibleDescriptionRole, f"{counts.get(t.id, 0)} 条笔记{status}")
            self.topic_list.addItem(it)
        self._select_topic_row(current)
        self.topic_list.blockSignals(False)
        active = sum(1 for n in self.lib.notes.values() if n.state == "active")
        total = len(self.lib.notes)
        self.total_label.setText(f"{active} 条使用中 · 共 {total} 条")

    def select_nav(self, kind: str):
        """切到「全部笔记 / 归档 / 回收站」。归档与回收站没有主导航项，走角落入口。"""
        if kind == "all":
            if self.nav.currentRow() == 0:
                self._on_nav_changed(0)
            else:
                self.nav.setCurrentRow(0)
            return
        if not self._show_library():
            self._sync_corner()
            return
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(-1)
        self.nav.blockSignals(False)
        self._clear_search()
        self.topic_list.blockSignals(True)
        self.topic_list.clearSelection()
        self.topic_list.setCurrentRow(-1)
        self.topic_list.blockSignals(False)
        self.view = (kind, None)
        self._sync_corner()
        self._reload_notes(animate=True)

    def _sync_corner(self):
        """角落的「归档 / 回收站」按钮跟随当前视图。"""
        kind = self.view[0]
        self.btn_archived.setChecked(kind == "archived")
        self.btn_trash.setChecked(kind == "trash")

    def _clear_search(self, focus: bool = False):
        """清掉搜索词（切换视图或按 Esc），免得列表停在上一轮的搜索结果里。

        切换视图时由调用方负责重载列表（focus=False）；按 Esc 时这里直接把
        当前视图的列表恢复出来，否则列表会停在搜索结果上。
        """
        had_results = bool(self._search_buf)
        if focus and had_results and not self.save_now():
            return
        self._search_timer.stop()
        self._search_buf = ""
        self.search.clear()
        self.editor.set_highlight("")
        if focus:
            if had_results:
                self._reload_notes()
            if self.workspace.currentWidget() is self.document_page:
                self.editor.focus_document()
            else:
                self._focus_library()

    def _on_nav_changed(self, row: int):
        if row < 0:
            return
        if not self._show_library():
            with QSignalBlocker(self.nav):
                self.nav.setCurrentRow(0 if self.view[0] == "all" else -1)
            return
        kind = "all"
        self._clear_search()
        self.topic_list.blockSignals(True)
        self.topic_list.clearSelection()
        self.topic_list.setCurrentRow(-1)
        self.topic_list.blockSignals(False)
        self.view = (kind, None)
        self._sync_corner()
        self._reload_notes(animate=True)

    def _on_topic_changed(self, row: int):
        # 排序期间当前行仅指示移动目标。Qt 聚焦列表时也会自动选中第一行。
        if row < 0 or self.topic_list.reordering:
            return
        it = self.topic_list.item(row)
        if not it:
            return
        if not self._show_library():
            self.refresh_topics()
            return
        self._activate_topic(it.data(Qt.UserRole).id)
        self._reload_notes(animate=True)

    def _activate_topic(self, topic_id):
        self._clear_search()
        with QSignalBlocker(self.nav):
            self.nav.setCurrentRow(-1)
        self.view = ("topic", topic_id)
        self._sync_corner()

    def _topic_menu(self, pos):
        it = self.topic_list.itemAt(pos)
        if not it:
            self._topic_sort_menu(pos)
            return
        topic = it.data(Qt.UserRole)
        menu = QMenu(self)
        a_new = menu.addAction(glyph("plus"), "在此主题新建笔记")
        menu.addSeparator()
        a_rename = menu.addAction(glyph("pencil"), "重命名主题…")
        a_archive = menu.addAction(glyph("archive"), "取消归档主题" if topic.state == "archived" else "归档主题")
        a_delete = menu.addAction(glyph("trash"), "删除主题")
        act = self.topic_list.exec_context_menu(menu, self.topic_list.viewport().mapToGlobal(pos))
        menu.deleteLater()
        if self.lib.topics.get(topic.id) is not topic:
            return
        if act is a_new:
            self.new_note(topic_id=topic.id)
        elif act is a_archive:
            self.toggle_topic_archive(topic)
        elif act is a_rename:
            from .dialogs import InputDialog

            dlg = InputDialog(self, "重命名主题", "主题名称", text=topic.name)
            name = dlg.value if dlg.exec_() else None
            if name:
                if self._topic_name_taken(name, exclude_id=topic.id):
                    info(self, "已有同名主题", f"已经有一个叫「{name}」的主题了，换个名字吧。")
                    return
                if self._change_topic("重命名主题", topic, self.lib.rename_topic, name):
                    self._reload_notes(preserve_scroll=True)
        elif act is a_delete:
            if not self.save_now():
                return
            cnt = self.lib.topic_note_count(topic.id) - self.lib.topic_note_count(topic.id, "trash")
            if cnt:
                if not confirm(
                    self,
                    "删除主题",
                    f"「{topic.name}」里还有 {cnt} 条笔记，删除主题会把它们一起移到回收站。继续？",
                    danger=True,
                ):
                    return
            if self._change_topic("删除主题", topic, self.lib.delete_topic, include_notes=True):
                self.select_nav("all")

    def _change_topic(self, label, topic, operation, *args, include_notes=False) -> bool:
        children = [n.id for n in self.lib.notes.values() if n.topic_id == topic.id] if include_notes else ()
        try:
            with self.undoable(f"{label}「{topic.name}」", note_ids=children, topic_ids=[topic.id]):
                operation(topic.id, *args)
        except (OSError, VaultError):
            self._toast(f"{label}未能保存，请检查数据目录后重试", 6000)
            return False
        self.refresh_topics()
        return True

    def _topic_sort_menu(self, pos):
        self._topic_sort_at(self.topic_list.viewport().mapToGlobal(pos))

    def _show_topic_sort(self, button):
        self._topic_sort_at(button.mapToGlobal(QPoint(0, button.height())))

    def _topic_sort_at(self, pos):
        menu = QMenu(self)
        a_name = menu.addAction(glyph("type"), "主题按名称排序")
        a_count = menu.addAction(glyph("numbered"), "主题按笔记数排序")
        a_time = menu.addAction(glyph("clock"), "主题按最近更新排序")
        can_sort = sum(topic.state != "trash" for topic in self.lib.topics.values()) > 1
        for action in (a_name, a_count, a_time):
            action.setEnabled(can_sort)
        a_custom = menu.addAction("自定义排序")
        a_custom.setEnabled(self.topic_list.reordering or self.topic_list.count() > 1)
        a_custom.setCheckable(True)
        a_custom.setChecked(self.topic_list.reordering)
        menu.addSeparator()
        group = QActionGroup(menu)
        for mode, label in (
            ("active", "只显示未归档主题"),
            ("archived", "只显示已归档主题"),
            ("all", "显示所有主题"),
        ):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.topic_filter == mode)
            action.setData(mode)
            group.addAction(action)
        act = self.topic_list.exec_context_menu(menu, pos)
        menu.deleteLater()
        if act is a_name:
            self.sort_topics("name")
        elif act is a_count:
            self.sort_topics("count")
        elif act is a_time:
            self.sort_topics("updated")
        elif act is a_custom:
            self._set_manual_topic_sort(a_custom.isChecked())
        elif act is not None and act.actionGroup() is group:
            self._set_topic_filter(act.data())

    def _set_topic_filter(self, mode: str):
        if mode == self.topic_filter:
            return
        if not self.save_now():
            return
        try:
            self.settings.set("topic_filter", mode)
        except OSError:
            self._toast("主题筛选未能保存，请检查设置目录后重试", 6000)
            return
        self._set_manual_topic_sort(False)
        self.topic_filter = mode
        self.refresh_topics()
        if self.view[0] == "topic" and not self._topic_visible(self.lib.topics.get(self.view[1])):
            self.select_nav("all")

    def sort_topics(self, by: str):
        """把主题列表重新排一遍（只影响非回收站主题，结果写回 order）。"""
        self._set_manual_topic_sort(False)
        topics = [t for t in self.lib.topics.values() if t.state != "trash"]
        if len(topics) < 2:
            return
        from functools import cmp_to_key

        from ..store import compare_zh

        if by == "name":
            # 中文主题名按拼音排，不然「阿/白/陈」会变成码位乱序
            topics.sort(
                key=cmp_to_key(
                    lambda a, b: compare_zh(a.name, b.name)
                    or ((a.created_at > b.created_at) - (a.created_at < b.created_at))
                )
            )
            label = "名称"
        elif by == "count":
            counts = self.lib.note_counts()
            arch = self.lib.note_counts("archived")
            n_of = lambda t: (arch if t.state == "archived" else counts).get(t.id, 0)  # noqa: E731
            topics.sort(key=cmp_to_key(lambda a, b: (n_of(b) - n_of(a)) or compare_zh(a.name, b.name)))
            label = "笔记数"
        else:
            topics.sort(key=lambda t: (t.updated_at or t.created_at or ""), reverse=True)
            label = "最近更新"
        if self._save_topic_order([t.id for t in topics], f"主题按{label}排序"):
            self._toast(f"主题已按{label}排序")

    def _save_topic_order(self, ids, label: str) -> bool:
        try:
            with self.undoable(label, topic_ids=ids):
                self.lib.reorder_topics(ids)
        except (OSError, VaultError):
            self._toast("主题排序未能保存，请检查数据目录后重试", 6000)
            return False
        self.refresh_topics()
        return True

    def _set_manual_topic_sort(self, enabled: bool):
        if enabled == self.topic_list.reordering:
            return
        self.topic_list.set_reordering(enabled)
        self.btn_finish_topic_sort.setVisible(enabled)
        if enabled:
            if self.topic_list.currentRow() < 0 and self.topic_list.count():
                self.topic_list.setCurrentRow(0)
            self.topic_list.setFocus()
        else:
            self._select_topic_row(self.view[1])
            if self.workspace.currentWidget() is self.document_page:
                self.editor.focus_document()
            elif self.view[0] != "topic":
                self._focus_library()

    def _move_visible_topic(self, source: int, target: int):
        topics = sorted(
            (t for t in self.lib.topics.values() if t.state != "trash"),
            key=lambda t: (t.order, t.created_at),
        )
        visible = [t for t in topics if self._topic_visible(t)]
        if source == target or not (0 <= source < len(visible) and 0 <= target < len(visible)):
            return
        moved = visible.pop(source)
        visible.insert(target, moved)
        # Preserve the slots occupied by topics hidden by the current filter.
        ordered = iter(visible)
        ids = [next(ordered).id if self._topic_visible(t) else t.id for t in topics]
        bar = self.topic_list.verticalScrollBar()
        scroll = bar.value()
        if self._save_topic_order(ids, "自定义主题排序"):
            self.topic_list.doItemsLayout()
            bar.setValue(scroll)

    def _topic_name_taken(self, name: str, exclude_id: str | None = None) -> bool:
        """是否已有同名主题（回收站里的不算，重命名自己也不算）。"""
        key = name.strip()
        return any(
            t.name.strip() == key and t.state != "trash" and t.id != exclude_id
            for t in self.lib.topics.values()
        )

    def new_topic(self):
        from .dialogs import InputDialog

        dlg = InputDialog(self, "新建主题", "主题名称", placeholder="比如：日记、工作、读书")
        name = dlg.value if dlg.exec_() else None
        if not name:
            return
        if self._topic_name_taken(name):
            info(self, "已有同名主题", f"已经有一个叫「{name}」的主题了，换个名字吧。")
            return
        try:
            with self.undoable("新建主题") as scope:
                t = self.lib.add_topic(name)
                scope.topics.add(t.id)
        except (OSError, VaultError):
            self._toast("新建主题未能保存，请检查数据目录后重试", 6000)
            return
        self._set_manual_topic_sort(False)
        if self.topic_filter == "archived":
            self._set_topic_filter("active")
        self.refresh_topics()
        for i in range(self.topic_list.count()):
            if self.topic_list.item(i).data(Qt.UserRole).id == t.id:
                self.topic_list.setCurrentRow(i)
                break
    # ---------------- 列表 ----------------
    def _current_notes(self) -> list[Note]:
        kind, tid = self.view
        order = getattr(self, "sort_mode", "created")
        if kind == "all":
            return self.lib.sorted_notes(state="active", order="created")
        if kind == "archived":
            return self.lib.sorted_notes(state="archived", order=order)
        if kind == "trash":
            return self.lib.sorted_notes(state="trash", order=order)
        t = self.lib.topics.get(tid)
        state = "archived" if (t and t.state == "archived") else "active"
        return self.lib.topic_notes(tid, state=state, order=order)

    def _reload_notes(self, select_id: str | None = None, animate: bool = False, *,
                      preserve_scroll: bool = False, result_row: int | None = None,
                      restore_checks: set[str] | None = None):
        kind, tid = self.view
        scroll = self.note_list.verticalScrollBar().value()
        title = "全部笔记"
        if kind == "archived":
            title = "归档"
        elif kind == "trash":
            title = "回收站"
        elif kind == "topic":
            t = self.lib.topics.get(tid)
            title = t.name if t else "主题"
        if self._search_buf:
            # 搜索和手机版一样是「全库搜索」：当前在回收站里才只搜回收站
            notes = self.lib.search(self._search_buf, state="trash" if kind == "trash" else "active")
            # 搜索结果也跟着当前的排序方式走，不然和列表其它时候不一致
            order = "created" if kind == "all" else self.sort_mode
            if order != "updated":
                self.lib.sort_notes(notes, order)
        else:
            notes = self._current_notes()
        target = select_id
        if result_row is None and not target and self.editor.note:
            target = self.editor.note.id
        found = next((row for row, note in enumerate(notes) if note.id == target), -1) if target else -1
        if found < 0 and result_row is not None and notes:
            found = len(notes) - 1 if result_row == -1 else 0
        next_note = notes[found] if found >= 0 else None
        if next_note is not self.editor.note and not self.save_now():
            return
        delegate = self.note_list.itemDelegate()
        if delegate is not None:
            delegate.refresh_covers()
            delegate.show_topic = kind in ("all", "archived") or bool(self._search_buf)
            delegate.term = self._search_buf or ""
        self.header_label.setText("搜索结果" if self._search_buf else title)
        self.header_label.setToolTip(title if not self._search_buf else self._search_buf)
        # 「全部笔记」固定按时间，排序菜单在这里没有意义，置灰并说明
        fixed = kind == "all"
        self.btn_sort.setEnabled(not fixed)
        self._sync_sort_menu()
        if fixed:
            self.btn_sort.setText("最近创建")
            self.btn_sort.setToolTip("全部笔记按创建时间倒序排列")

        self._pending_reveal = None
        selected = self.note_list.selectedItems() if preserve_scroll else []
        keep_selection = len(selected) > 1 or self.selection_button.isChecked()
        checked = {item.data(Qt.UserRole) for item in selected} if keep_selection else set()
        if restore_checks is not None:
            checked = restore_checks
        self.note_list.blockSignals(True)
        self.note_list.setUpdatesEnabled(False)
        try:
            self.note_list.clear()
            for n in notes:
                title = n.title.strip() if n.title else ""
                it = QListWidgetItem(title or n.display_title(self.lib.content(n.id)))
                it.setData(Qt.UserRole, n.id)
                self.note_list.addItem(it)
                if n.id in checked:
                    it.setSelected(True)
        finally:
            self.note_list.setUpdatesEnabled(True)
            self.note_list.blockSignals(False)
        count = f"{len(notes)} 条笔记"
        if self._search_buf:
            query = " ".join(self._search_buf.split())
            detail = f"「{query[:36]}{'…' if len(query) > 36 else ''}」"
            count = f"{count}匹配  ·  {detail}"
        self.count_label.setText(count)
        self.count_label.setTextFormat(Qt.PlainText)
        self.library_empty.setVisible(not notes)
        self.note_list.setVisible(bool(notes))
        self.selection_button.setEnabled(bool(notes))
        if notes:
            self.note_list.update_grid()
        else:
            if self._search_buf:
                self.list_empty.setText("没有找到匹配的笔记")
            elif kind == "trash":
                self.list_empty.setText("回收站是空的")
            elif kind == "archived":
                self.list_empty.setText("还没有归档的笔记")
            else:
                self.list_empty.setText("这里还没有笔记")
            self.empty_create.setVisible(kind not in ("trash", "archived") and not self._search_buf)
            self._sync_empty_icon()

        if found >= 0:
            self.note_list.blockSignals(True)
            if checked:
                self.note_list.setCurrentRow(found, QItemSelectionModel.NoUpdate)
            else:
                self._set_grid_row(found)
            self.note_list.blockSignals(False)
            if select_id:
                self._smooth_scroll_to(found)
            if self.editor.note is not next_note:
                on_grid = self.workspace.currentWidget() is self.library_page
                self.editor.set_note(next_note, focus=False, defer_preview=on_grid)
            else:
                self.editor.refresh_note_meta()
            self._sync_document_topic(next_note)
        else:
            self.note_list.blockSignals(True)
            self.note_list.setCurrentRow(-1)
            self.note_list.blockSignals(False)
            if not preserve_scroll:
                self.note_list.scrollToTop()
            self._show_library()
            self.editor.set_note(None, focus=False)

        if preserve_scroll and notes:
            self.note_list.doItemsLayout()
            self.note_list.verticalScrollBar().setValue(scroll)
        if animate and notes:
            self.note_list.reveal_cards()
        self._sync_batch_actions()

    def _reveal_pending_card(self):
        if self._pending_reveal is None:
            return
        row = self._pending_reveal
        self._pending_reveal = None
        if row == self.note_list.currentRow():
            self._smooth_scroll_to(row, ms=0)

    def _smooth_scroll_to(self, row: int, ms: int = BASE):
        """选中项不在视野里时平滑滚过去，而不是瞬间跳。"""
        item = self.note_list.item(row)
        if item is None:
            return
        self._pending_reveal = None
        rect = self.note_list.visualItemRect(item)
        if not rect.isValid():
            # Batched layout extends the scroll range as more cards become available.
            self._pending_reveal = row
            return
        if not ms:
            self.note_list.scrollToItem(item)
            return
        if self.note_list.viewport().rect().contains(rect):
            return
        bar = self.note_list.verticalScrollBar()
        target = max(bar.minimum(), min(bar.maximum(), bar.value() + rect.top() - 6))
        self._note_wheel.scroll_to(target, ms)

    def _check_reminders(self):
        """窗口可见时显示到期提醒，每条只显示一次。"""
        if not self.isVisible() or self.isMinimized():
            return
        due = self.lib.due_reminders()
        if not due:
            return
        names = "、".join(n.display_title(self.lib.content(n.id)) for n in due[:3])
        if len(due) > 3:
            names += " 等"
        text = f"{len(due)} 条笔记到时间了：{names}"
        self._toast(text, 6000)
        self._reload_notes(select_id=self.editor.note.id if self.editor.note else None)

    def _on_notes_delete_key(self, note_ids):
        """列表上按 Delete：移到回收站（回收站里的笔记不在这里处理）。"""
        ids = [
            i
            for i in note_ids
            if i in self.lib.notes and self.lib.notes[i].state != "trash"
        ]
        if not ids:
            self._toast("回收站里的笔记请用右键彻底删除")
            return
        from .dialogs import confirm

        if not confirm(self, "移到回收站", f"把 {len(ids)} 条笔记移到回收站？", danger=True):
            return
        if self._bulk_apply(ids, "delete"):
            self._toast(f"已移到回收站（{len(ids)} 条）")

    def _move_targets(self):
        """右键「移动到主题」的可选目标：正常主题 + 归档主题（回收站里的不给选）。"""
        ts = [t for t in self.lib.topics.values() if t.state != "trash"]
        ts.sort(key=lambda t: (t.order, t.created_at))
        return ts

    def _move_label(self, t) -> str:
        return t.name + ("（已归档）" if t.state == "archived" else "")

    def _on_notes_dropped(self, note_ids, topic_id: str):
        """把笔记（可多选）拖到左侧主题上：批量移动到该主题。"""
        ids = [i for i in dict.fromkeys(note_ids) if (n := self.lib.notes.get(i))
               and n.state != "trash" and n.topic_id != topic_id]
        if ids and self._bulk_apply(ids, "move", topic_id) and len(ids) > 1:
            self._toast(f"已移动 {len(ids)} 条笔记")

    def _on_note_changed(self, row: int):
        if row < 0:
            return
        it = self.note_list.item(row)
        if not it:
            return
        nid = it.data(Qt.UserRole)
        note = self.lib.notes.get(nid)
        if note is None or note is self.editor.note:
            return
        if not self.save_now():
            current = self.editor.note
            previous = next((i for i in range(self.note_list.count())
                             if current and self.note_list.item(i).data(Qt.UserRole) == current.id), -1)
            with QSignalBlocker(self.note_list):
                self.note_list.setCurrentRow(previous)
            return
        self.editor.set_note(note, focus=False, defer_preview=self.workspace.currentWidget() is self.library_page)

    def _note_menu(self, pos):
        it = self.note_list.itemAt(pos)
        if not it:
            return
        items = self.note_list.selectedItems()
        if it.isSelected() and len(items) > 1:
            self._bulk_menu(pos, items)
            return
        nid = it.data(Qt.UserRole)
        note = self.lib.notes.get(nid)
        if not note:
            return
        self._show_note_actions(note, self.note_list.viewport().mapToGlobal(pos))

    def open_history(self, note_id: str) -> None:
        """查看 / 恢复这条笔记的历史版本。"""
        note = self.lib.notes.get(note_id)
        if not note:
            return
        if not self.save_now():
            return
        dlg = HistoryDialog(self, self.lib, note_id)
        if dlg.exec_() != QDialog.Accepted:
            return
        data = dlg.version_data()
        if not data:
            return
        if self.lib.notes.get(note_id) is not note:
            self._toast("笔记已变更，请重新打开历史版本")
            return
        try:
            with self.undoable("恢复历史版本", note_ids=[note_id], topic_ids=[note.topic_id]):
                self.lib.restore_version(note_id, data)
        except (OSError, VaultError, ValueError, TypeError):
            self._toast("恢复失败，请检查历史版本和笔记目录后重试", 6000)
            return
        self.editor.set_note(note, focus=False, defer_preview=self.workspace.currentWidget() is self.library_page)
        self._reload_notes(select_id=note_id)
        self._refresh_item(note_id)
        self._toast("已恢复到这版内容（Ctrl+Z 可撤回）")

    def _move_menu(self, menu, notes, label):
        targets = menu.addMenu(glyph("move"), label)
        if notes[0].state == "trash":
            targets.menuAction().setVisible(False)
            return targets
        sources = {note.topic_id for note in notes}
        for topic in self._move_targets():
            if len(sources) == 1 and topic.id in sources:
                continue
            caption = self._move_label(topic).replace("&", "&&")
            icon = "archive" if topic.state == "archived" else "folder"
            targets.addAction(glyph(icon), caption).setData(topic.id)
        targets.menuAction().setEnabled(not targets.isEmpty())
        return targets

    def _show_note_actions(self, note, pos):
        if not self.save_now():
            return
        nid = note.id
        menu = QMenu(self)
        on_grid = self.workspace.currentWidget() is self.library_page
        a_open = menu.addAction(glyph("open"), "打开笔记") if on_grid else None
        if on_grid:
            menu.addSeparator()
        pinned, archived = bool(note.pinned_at), note.state == "archived"
        a_pin = menu.addAction(glyph("pin"), "取消置顶" if pinned else "置顶")
        color_menu = self._color_menu(menu, [note])
        menu.addSeparator()
        a_arch = menu.addAction(glyph("archive"), "取消归档" if archived else "归档")
        topic = self.lib.topics.get(note.topic_id)
        if topic and topic.state == "archived":
            a_arch.setText("随主题归档")
            a_arch.setEnabled(False)
        move_menu = self._move_menu(menu, [note], "移动到主题")
        if note.state == "trash":
            for action in (a_pin, a_arch, color_menu.menuAction()):
                action.setVisible(False)
        a_history = menu.addAction(glyph("clock"), "历史版本…")
        a_dup = menu.addAction(glyph("copy"), "复制笔记")
        a_dup.setEnabled(nid not in self.lib.unreadable and topic is not None and topic.state != "trash")
        a_copy_md = menu.addAction(glyph("markdown"), "复制为 Markdown")
        a_export_md = menu.addAction(glyph("export"), "导出为 Markdown…")
        a_export_pdf = menu.addAction(glyph("file"), "导出为 PDF…")
        menu.addSeparator()
        a_del = a_restore = a_purge = None
        if note.state == "trash":
            a_restore = menu.addAction(glyph("restore"), "从回收站恢复")
            a_purge = menu.addAction(glyph("trash"), "彻底删除")
        else:
            a_del = menu.addAction(glyph("trash"), "删除到回收站")
        act = self.note_list.exec_context_menu(menu, pos)
        menu.deleteLater()
        if act is None or self.lib.notes.get(nid) is not note or not act.isEnabled():
            return
        if act is a_open:
            for row in range(self.note_list.count()):
                item = self.note_list.item(row)
                if item.data(Qt.UserRole) == nid:
                    self._set_grid_row(row)
                    self._open_grid_note(item)
                    break
            return
        if act is a_history:
            self.open_history(nid)
            return
        if act is a_copy_md:
            QApplication.clipboard().setText(note_markdown(note, self.lib.content(nid)))
            self._toast("已复制 Markdown")
            return
        if act is a_export_md:
            self._export_markdown(note)
            return
        if act is a_export_pdf:
            self._export_pdf(note)
            return
        if act is a_purge:
            if not confirm(self, "彻底删除", "这条笔记会被永久删除，无法恢复。继续？", danger=True):
                return
            if self._bulk_apply([nid], "purge"):
                self._toast("已永久删除")
            return
        if act is a_del:
            self._bulk_apply([nid], "delete")
            return
        if act in move_menu.actions():
            self._bulk_apply([nid], "move", act.data())
            return

        if act is a_pin:
            self._bulk_apply([nid], "unpin" if pinned else "pin")
        elif act is a_arch:
            self._bulk_apply([nid], "unarchive" if archived else "archive")
        elif act is a_restore:
            self._bulk_apply([nid], "restore")
        elif act.parent() is color_menu:
            self._bulk_apply([nid], "color", act.data())
        elif act is a_dup:
            self._duplicate_note(note)

    def _duplicate_note(self, note):
        try:
            if note.password and not self.editor._unlock_vault("复制账号笔记需要解锁解析密码。"):
                return
            if self.lib.notes.get(note.id) is not note or note.id in self.lib.unreadable:
                return
            with self.undoable("复制笔记", topic_ids=[note.topic_id]) as scope:
                drafts = [(note, self.lib.content(note.id))]
                copy, = self.lib.add_notes(note.topic_id, drafts, vault=current_vault())
                scope.notes.add(copy.id)
        except SecretError:
            self._toast("无法读取原笔记的账号密码，已取消复制", 6000)
            return
        except (OSError, VaultError):
            self._toast("复制未能保存，请检查数据目录后重试", 6000)
            return
        self.refresh_topics()
        if self.view[0] == "trash" or note.state != copy.state:
            self.select_nav("archived" if copy.state == "archived" else "all")
        self._reload_notes(select_id=copy.id, animate=True)
        self._toast("已复制笔记")

    def _color_menu(self, menu, notes):
        colors = menu.addMenu(glyph("palette"), "颜色标记")
        selected = {note.color for note in notes}
        for name, col in NOTE_COLORS:
            action = colors.addAction(color_icon(col), name)
            action.setData(col)
            action.setCheckable(True)
            action.setChecked(selected == {col})
        return colors

    def _bulk_menu(self, pos, items):
        """多选时的批量操作菜单。"""
        self._bulk_menu_at(self.note_list.viewport().mapToGlobal(pos), items)

    def _bulk_menu_at(self, pos, items):
        ids = [it.data(Qt.UserRole) for it in items if it.data(Qt.UserRole) in self.lib.notes]
        n = len(ids)
        if not n:
            return
        notes = [self.lib.notes[nid] for nid in ids]
        menu = QMenu(self)
        color_menu = None
        if self.view[0] == "trash":
            a_restore = menu.addAction(glyph("restore"), f"恢复 {n} 条")
            a_purge = menu.addAction(glyph("trash"), f"彻底删除 {n} 条")
            a_pin = a_arch = None
        else:
            a_purge = None
            pinned = all(note.pinned_at for note in notes)
            a_pin = menu.addAction(glyph("pin"), f"取消置顶 {n} 条" if pinned else f"置顶 {n} 条")
            color_menu = self._color_menu(menu, notes)
            arch = all(note.state == "archived" for note in notes)
            a_arch = menu.addAction(glyph("archive"), f"取消归档 {n} 条" if arch else f"归档 {n} 条")
            if arch and any(
                (topic := self.lib.topics.get(self.lib.notes[i].topic_id)) and topic.state == "archived" for i in ids
            ):
                a_arch.setText("选择中包含随主题归档的笔记")
                a_arch.setEnabled(False)
            a_restore = None
        move_menu = self._move_menu(menu, notes, f"移动到主题（{n} 条）")
        menu.addSeparator()
        a_del = menu.addAction(glyph("trash"), f"删除 {n} 条") if self.view[0] != "trash" else None
        act = self.note_list.exec_context_menu(menu, pos)
        menu.deleteLater()
        if act is None or not act.isEnabled() or any(self.lib.notes.get(note.id) is not note for note in notes):
            return
        if act is a_pin:
            self._bulk_apply(ids, "unpin" if pinned else "pin")
        elif color_menu is not None and act.parent() is color_menu:
            self._bulk_apply(ids, "color", act.data())
        elif act is a_arch:
            self._bulk_apply(ids, "unarchive" if arch else "archive")
        elif act is a_restore:
            self._bulk_apply(ids, "restore")
        elif act is a_purge:
            if confirm(self, "彻底删除", f"{n} 条笔记会被永久删除，无法恢复。继续？", danger=True):
                self._bulk_apply(ids, "purge")
        elif act is a_del:
            self._bulk_apply(ids, "delete")
        elif act in move_menu.actions():
            self._bulk_apply(ids, "move", act.data())

    def _bulk_apply(self, ids, kind: str, payload=None):
        """单条、批量、编辑工具栏共用保存、撤销和刷新流程。"""
        if not self.save_now():
            return False
        ids = [nid for nid in dict.fromkeys(ids) if nid in self.lib.notes]
        if not ids:
            return False
        labels = {
            "pin": "置顶",
            "unpin": "取消置顶",
            "archive": "归档",
            "unarchive": "取消归档",
            "restore": "从回收站恢复",
            "delete": "移到回收站",
            "purge": "彻底删除",
            "move": "移动到主题",
            "color": "颜色标记",
            "reminder": "设置提醒" if payload else "清除提醒",
        }
        label = labels[kind] if len(ids) == 1 else f"{labels[kind]} {len(ids)} 条笔记"
        try:
            state_keys = ("selection",) if kind == "move" else ()
            with self.undoable(label, note_ids=ids, state_keys=state_keys):
                changed = self.lib.apply_note_action(ids, kind, payload)
        except (OSError, VaultError):
            self._toast("操作未能保存，请检查数据目录后重试", 6000)
            return False
        if not changed:
            return False
        if kind in ("color", "reminder"):
            # 状态标识不影响排序和筛选，无需重建卡片或重置文字选区。
            self.editor.refresh_note_meta()
            self.note_list.viewport().update()
        else:
            if kind not in ("pin", "unpin"):
                self.refresh_topics()
            self._reload_notes(preserve_scroll=True)
        return True

    # ---------------- 编辑保存 ----------------
    def new_note(self, note_type: str = "note", *, topic_id: str | None = None):
        if not self.save_now():
            return
        kind, tid = self.view
        topic_id = topic_id or (tid if kind == "topic" else None)
        if not topic_id:
            topics = self.lib.sorted_topics()
            if not topics:
                self.new_topic()
                topics = self.lib.sorted_topics()
                if not topics:
                    return
            # 全部/归档视图里新建：优先落到上次用过的主题，别每次都塞给第一个
            last = self.settings.get("last_topic_id", "")
            t = self.lib.topics.get(last)
            if not t or t.state != "active":
                t = topics[0]
            topic_id = t.id
        try:
            with self.undoable(f"新建{TYPE_LABELS.get(note_type, '笔记')}", topic_ids=[topic_id]) as scope:
                note = self.lib.add_note(topic_id, note_type, "", None)
                scope.notes.add(note.id)
        except (OSError, VaultError):
            self._toast("新建笔记未能保存，请检查数据目录后重试", 6000)
            return
        self._set_manual_topic_sort(False)
        topic = self.lib.topics[topic_id]
        if not self._topic_visible(topic):
            self.topic_filter = topic.state
        try:
            self.settings.update({"last_topic_id": topic_id, "topic_filter": self.topic_filter})
        except OSError:
            self._toast("笔记已创建，主题偏好未能保存", 6000)
        self._activate_topic(topic_id)
        self.refresh_topics()
        self._reload_notes(select_id=note.id, animate=True)
        self._open_document()

    def _on_content_changed(self, note_id: str, content: str | None, title: str):
        # A later metadata edit must keep a pending body, including an intentional clear.
        if content is None and self._pending_save and self._pending_save[0] == note_id:
            content = self._pending_save[1]
        self._pending_save = (note_id, content, title)
        self._save_timer.start()

    def _on_meta_changed(self):
        self.refresh_topics()
        self._reload_notes()

    def _flush_save(self) -> bool:
        if not self._pending_save:
            return True
        note_id, content, title = self._pending_save
        note = self.lib.notes.get(note_id)
        if not note:
            self._pending_save = None
            return True
        try:
            if content is not None:
                self.lib.set_content(note_id, content)
                # If the index write fails, retry only the remaining metadata.
                self._pending_save = (note_id, None, title)
            if self.editor.note and self.editor.note.id == note_id:
                self.editor.flush_note()
            if note.type == "article" and title is not None:
                note.title = title.strip() or None
            self.lib.touch(note_id)
            self.lib.save()
        except OSError as exc:  # 磁盘满、目录只读、文件被杀软占用
            self._save_failed(exc)
            return False
        self._pending_save = None
        self._save_error_shown = False
        self.editor.mark_saved()
        self._refresh_item(note_id)
        return True

    def _save_failed(self, exc: OSError) -> None:
        """写盘失败时不要吞掉：把状态标成未保存，并提示一次原因。"""
        self.editor.save_state.setText("未保存")
        if getattr(self, "_save_error_shown", False):
            return
        self._save_error_shown = True
        self._toast("保存失败：磁盘可能已满，或数据目录没有写入权限", 6000)

    def save_now(self):
        self._save_timer.stop()
        return self._flush_save()

    def _refresh_item(self, note_id: str):
        item = self.note_list.currentItem()
        if item is None or item.data(Qt.UserRole) != note_id:
            # 切换卡片时，待保存的可能是前一条。
            items = (self.note_list.item(i) for i in range(self.note_list.count()))
            item = next((it for it in items if it.data(Qt.UserRole) == note_id), None)
        note = self.lib.notes.get(note_id)
        if item is not None and note is not None:
            item.setText(note.display_title(self.lib.content(note_id)))
            self.note_list.update(self.note_list.indexFromItem(item))

    def _toggle_preview(self):
        if not self.editor.note:
            return
        m = getattr(self.editor, "_mode", "split")
        self.editor.set_mode("preview" if m != "preview" else "split")
        self._open_document()

    def _show_edit_mode(self):
        if self.editor.note:
            self.editor.set_mode("edit")
            self._open_document()

    def _find_in_context(self):
        editor = self.editor
        if self.workspace.currentWidget() is self.document_page and any(
            widget.hasFocus() for widget in (editor.edit, editor.preview, editor.find_edit)
        ):
            editor.show_find()
        else:
            self._focus_search()

    def _on_search_changed(self, text: str):
        term = text.strip()
        if term == self._search_buf:
            self._search_timer.stop()
            return
        if not self._show_library():
            with QSignalBlocker(self.search):
                self.search.setText(self._search_buf)
            return
        # The applied query must continue to describe the cards on screen until the refresh.
        self._search_timer.start()

    def _apply_search(self, *, last=False, select_id=None) -> bool:
        self._search_timer.stop()
        if not self.save_now():
            return False
        term = self.search.text().strip()
        self._search_buf = term
        self.editor.set_highlight(term)
        result_row = (-1 if last else 0) if term else None
        self._reload_notes(select_id=select_id, animate=True, result_row=result_row)
        return True

    # ---------------- 数据操作 ----------------
    # ---------------- 拖拽导入 ----------------
    TEXT_EXTS = (".md", ".markdown", ".txt")

    @staticmethod
    def _droppable(path: str) -> bool:
        if not path:
            return False
        return path.lower().endswith(MainWindow.TEXT_EXTS)

    def _has_droppable(self, e) -> bool:
        md = e.mimeData()
        if md is None or not md.hasUrls():
            return False
        return any(self._droppable(u.toLocalFile()) for u in md.urls())

    def _accept_import(self, event) -> bool:
        # Shift 拖入时资源管理器可能建议移动。导入只读取源文件。
        if not (event.possibleActions() & Qt.CopyAction) or not self._has_droppable(event):
            event.ignore()
            return False
        event.setDropAction(Qt.CopyAction)
        event.accept()
        return True

    def dragEnterEvent(self, e):
        self._accept_import(e)

    def dragMoveEvent(self, e):
        self._accept_import(e)

    def dropEvent(self, e):
        if not self._accept_import(e):
            return
        paths = [url.toLocalFile() for url in e.mimeData().urls()]
        if not self._import_text_files([p for p in paths if self._droppable(p)]):
            e.ignore()

    @staticmethod
    def _text_draft(path: Path) -> tuple[Note, str]:
        raw = path.read_bytes()
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16")
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gbk")
        body = text.replace("\r\n", "\n").replace("\r", "\n")
        first, _, rest = body.partition("\n")
        title = first[2:].strip() if first.startswith("# ") else ""
        if title:
            # 只取走标题和一行分隔空行，保留代码缩进和 Markdown 行末换行。
            body = rest.removeprefix("\n")
        draft = Note(id="", topic_id="", type="article" if title else "note",
                     title=title or path.stem.strip() or "新笔记")
        return draft, body

    def _import_text_file(self, path: str):
        return self._import_text_files([path])

    def _import_text_files(self, paths):
        """拖入的可读文档作为一批导入，跳过库内和本批重复项。"""
        if not self.save_now():
            return False
        from ..store import note_fingerprint

        drafts = {}
        titles = set()
        failed = 0
        for path in paths:
            try:
                draft, body = self._text_draft(Path(path))
            except (OSError, UnicodeError):
                failed += 1
                continue
            titles.add((draft.type, draft.title))
            drafts.setdefault(note_fingerprint(draft, body), (draft, body))
        for note in self.lib.notes.values():
            if (note.type, note.title) in titles:
                drafts.pop(note_fingerprint(note, self.lib.content(note.id)), None)
        if not drafts:
            self._toast("文件读取失败，请检查文件和编码" if failed else "已有相同的笔记，已跳过重复导入。")
            return False

        topic_id = self.view[1] if self.view[0] == "topic" else None
        if not topic_id:
            topics = self.lib.sorted_topics()
            topic_id = topics[0].id if topics else None
        try:
            with self.undoable("导入文本", topic_ids=[topic_id] if topic_id else []) as scope:
                notes = self.lib.add_notes(topic_id, list(drafts.values()))
                scope.notes.update(note.id for note in notes)
                if topic_id is None:
                    scope.topics.add(notes[0].topic_id)
        except (OSError, VaultError):
            self._toast("导入未能保存，请检查数据目录后重试", 6000)
            return False
        first = notes[0]
        self._clear_search()
        self.refresh_topics()
        target = "archived" if first.state == "archived" else "all"
        if self.view[0] not in ("topic", target):
            self.select_nav(target)
        self._reload_notes(select_id=first.id, animate=True)
        self._open_document()
        message = f"已导入「{first.title}」" if len(paths) == 1 else f"已导入 {len(notes)} 条笔记"
        duplicates = len(paths) - len(notes) - failed
        if duplicates:
            message += f"，跳过重复 {duplicates} 条"
        if failed:
            message += f"，读取失败 {failed} 个文件"
        self._toast(message)
        return True

    def empty_trash(self):
        """回收站里彻底删掉，和手机版一样有二次确认。"""
        if not self.save_now():
            return
        notes = self.lib.sorted_notes(state="trash")
        if not notes:
            info(self, "清空回收站", "回收站是空的。")
            return
        if not confirm(
            self, "清空回收站", f"回收站里的 {len(notes)} 条笔记会被永久删除，无法恢复。继续？", danger=True
        ):
            return
        with self.undoable(f"清空回收站（{len(notes)} 条）", note_ids=[x.id for x in notes]):
            n = self.lib.empty_trash()
        self.refresh_topics()
        self._reload_notes(animate=True)
        self._toast(f"已永久删除 {n} 条笔记")

    def toggle_topic_archive(self, topic):
        if not self.save_now():
            return
        archive = topic.state != "archived"
        label = "归档主题" if archive else "取消归档主题"
        if not self._change_topic(label, topic, self.lib.archive_topic, archive, include_notes=True):
            return
        if self.view == ("topic", topic.id) and not self._topic_visible(topic):
            self.select_nav("all")
        else:
            self._reload_notes(animate=True)
        self._toast(f"已{label}「{topic.name}」")

    def open_settings(self, section_index=0):
        from .dialogs import SettingsDialog

        previous_font = self.settings.get("font_family", "宋体")
        default_size = METRICS["settings.size.default"]
        previous_size = self.settings.get("reading_size", default_size)
        dlg = SettingsDialog(
            self,
            self.settings,
            self.settings.get("theme_mode", "light"),
            getattr(self, "sort_mode", "created"),
            section_index,
            startup=self.startup,
        )
        if dlg.exec_() != QDialog.Accepted:
            return
        from .motion import configure as configure_motion
        from .theme import set_reading_size

        configure_motion(animations=self.settings.get("animations_enabled", True),
                         wheel_multiplier=self.settings.get("wheel_multiplier", 1.0))
        current_size = self.settings.get("reading_size", default_size)
        set_reading_size(current_size)
        if dlg.theme_changed:
            self.set_theme(self.settings.get("theme_mode", "light"))
        want_sort = dlg.cmb_sort.currentData()
        if want_sort != getattr(self, "sort_mode", "created"):
            self.set_sort(want_sort)
        want_font = dlg.cmb_font.currentData()
        if want_font != previous_font or current_size != previous_size:
            self.apply_font(want_font)
        sync_cfg = self.settings.get("sync") or {}
        if sync_cfg.get("enabled") and sync_cfg.get("autoSync", True) and not self._sync_paired():
            self._toast("到「设置 → 数据 → 云同步…」完成配对后，每 10 分钟自动同步。")
        self.autosync.note_settings_changed()

    def apply_font(self, family: str) -> None:
        """切换正文/预览字体：改 QSS + 给列表和编辑器换字体。"""
        from .theme import READING_SIZE, app_qss, reading_font, set_text_font

        family = set_text_font(family)
        if self.settings.get("font_family") != family:
            self.settings.set("font_family", family)

        app = QApplication.instance()
        app.setStyleSheet(app_qss())
        font = reading_font(app.font(), READING_SIZE)
        for w in self.editor.findChildren(QWidget):
            if isinstance(w, (QPlainTextEdit, QTextBrowser)):
                w.setFont(font)
        self.note_list.viewport().update()
        self.topic_list.viewport().update()
        self.editor.refresh_theme()
        self.update()

    def dedupe_dialog(self):
        """找出正文完全相同的笔记，勾选后移到回收站。"""
        if not self.save_now():
            return
        groups = self.lib.duplicate_groups()
        if not groups:
            info(self, "没有发现重复笔记", "所有笔记的正文都不相同。")
            return
        dlg = DuplicatesDialog(self, self.lib, groups)
        if not dlg.exec_():
            return
        ids = dlg.to_delete()
        if not ids:
            return
        n = self.lib.delete_notes(ids)
        self.refresh_topics()
        self._reload_notes()
        self._toast(f"已把 {n} 条重复笔记移到回收站")

    def _attachment_report(self):
        if not self.save_now():
            return None
        try:
            return self.lib.audit(snapshots=self.undo_stack.snapshots())
        except OSError:
            info(self, "数据检查", "无法读取笔记或附件目录，请检查资料库位置和访问权限。")
            return None

    def audit_data(self):
        """看看正文文件、附件跟 library.json 对不对得上。"""
        r = self._attachment_report()
        if r is None:
            return
        lines = [f"共 {r['notes']} 条笔记、{r['attachments']} 个附件文件。"]
        problems = False
        if r["missing_md"]:
            problems = True
            lines.append(f"\n正文文件缺失 {len(r['missing_md'])} 条（打开会是空内容）：")
            for _nid, title in r["missing_md"][:8]:
                lines.append(f"  · {title}")
            if len(r["missing_md"]) > 8:
                lines.append(f"  · 还有 {len(r['missing_md']) - 8} 条…")
        if r["missing_attachments"]:
            problems = True
            lines.append(f"\n引用到但磁盘上没有的图片 {len(r['missing_attachments'])} 个：")
            for name in r["missing_attachments"][:6]:
                lines.append(f"  · {name}")
            if len(r["missing_attachments"]) > 6:
                lines.append(f"  · 还有 {len(r['missing_attachments']) - 6} 个…")
        if r["incomplete"]:
            problems = True
            lines.append("\n部分正文或历史版本无法核对，已暂停附件清理。")
        elif r["unused_attachments"]:
            problems = True
            lines.append(
                f"\n没有被引用的图片 {len(r['unused_attachments'])} 个"
                "（可用「清理未使用的图片…」删掉）。"
            )
        if not problems:
            lines.append("\n没有发现问题，数据和文件是对得上的。")
        info(self, "数据检查", "\n".join(lines))

    def clean_attachments(self):
        """删掉 attachments/ 里没有任何笔记引用的图片（粘贴后又删掉文字常会留下）。"""
        report = self._attachment_report()
        if report is None:
            return
        if report["incomplete"]:
            info(self, "清理未使用的图片", "部分正文或历史版本无法核对，已暂停清理。请先检查数据完整性。")
            return
        unused = report["unused_attachments"]
        if not unused:
            info(self, "清理未使用的图片", "没有发现多余的图片，附件目录是干净的。")
            return
        try:
            revisions = {name: file_revision(self.lib.attachment_path(name)) for name in unused}
        except OSError:
            self._toast("附件目录已变化，请重新检查")
            return
        size = sum(revision[0] for revision in revisions.values())
        sample = "、".join(unused[:3]) + ("…" if len(unused) > 3 else "")
        if not confirm(
            self,
            "清理未使用的图片",
            f"有 {len(unused)} 个图片文件没有被任何笔记引用（约 {size / 1024 / 1024:.1f} MB）：\n{sample}\n\n"
            "已保留历史版本和撤销记录引用的图片。删除其余文件后无法直接撤销，继续？",
            danger=True,
        ):
            return
        if not self.save_now():
            return
        try:
            unchanged = [name for name, revision in revisions.items()
                         if file_revision(self.lib.attachment_path(name)) == revision]
            n = self.lib.purge_attachments(unchanged, snapshots=self.undo_stack.snapshots())
        except OSError:
            self._toast("附件目录已变化，请重新检查")
            return
        skipped = len(unused) - n
        self._toast(f"已清理 {n} 个文件" + (f"，保留 {skipped} 个文件" if skipped else ""))

    def backup_dialog(self, *, owner=None):
        from .dialogs import BackupDialog

        if self.autosync.running():
            self._toast("后台同步正在运行，请稍后再打开备份。")
            return
        if not self.save_now():
            return
        self.autosync.pause()
        try:
            d = BackupDialog(owner if owner is not None else self, self.lib)
            if d.exec_() and d.restored:
                self.settings.load()
                self._reload_library(already_loaded=True)
        finally:
            self.autosync.resume()

    def open_data_dir(self):
        from PyQt5.QtGui import QDesktopServices
        from PyQt5.QtCore import QUrl

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.lib.root)))

    def _sync_paired(self) -> bool:
        try:
            from ..sync import CredentialStore, normalize_server_url

            store = CredentialStore()
            data = store.load() or {}
            cfg = self.settings.get("sync") or {}
            server = normalize_server_url(str(cfg.get("serverUrl") or ""))
        except Exception:
            return False
        return bool(server and data.get(server))

    def open_sync_dialog(self, *, owner=None):
        from .sync_ui import SyncDialog

        if self.autosync.running():
            self._toast("后台同步正在运行，请稍后再打开同步窗口。")
            return
        if not self.save_now():
            return
        self.autosync.pause()
        try:
            dlg = SyncDialog(owner if owner is not None else self, self.settings, self.lib, autosync=self.autosync)
            dlg.exec_()
            if dlg.restored:
                self._reload_library()
        finally:
            self.autosync.resume()

    def _reload_library(self, *, already_loaded=False):
        """同步或手动恢复后丢弃旧库的编辑和撤销记录。"""
        self.editor.set_note(None)
        try:
            if not already_loaded:
                self.lib.load()
            if self.lib.load_error:
                raise OSError(self.lib.load_error)
            self.undo_stack = UndoStack(self.lib)
        except Exception as exc:  # noqa: BLE001
            error(self, "重新读取笔记库失败", f"{exc}")
            return
        if not self._restore_pending:
            self.view = ("all", None)
            self.refresh_topics()
            self.select_nav("all")
        self._toast("笔记库已更新")

    def _toast(self, text: str, ms: int = 1600):
        self.notice.present(text, ms)

    def _export_markdown(self, note: Note):
        content = self.lib.content(note.id)
        t = self.lib.topics.get(note.topic_id)
        title = note.display_title(content, t.name if t else "")
        safe = re.sub(r'[\\/:*?"<>|]', "_", title).strip()[:60] or "未命名"
        path, _ = QFileDialog.getSaveFileName(self, "导出为 Markdown", f"{safe}.md", "Markdown (*.md)")
        if not path:
            return
        p = Path(path)
        try:
            counts = export_markdown_note(self.lib, note, p)
        except OSError as e:
            error(self, "导出失败", str(e))
            return
        details = []
        if counts["attachments"] or counts["reused"]:
            details.append(f"附件新增 {counts['attachments']} 个，复用 {counts['reused']} 个。")
        if counts["missing"]:
            details.append(f"原笔记缺少 {counts['missing']} 个附件。已保留正文中的引用。")
        info(self, "已导出", "\n".join([f"已保存到\n{p}", *details]))

    def _export_pdf(self, note: Note):
        """用 Markdown 预览的排版生成浅底 PDF。"""
        from PyQt5.QtGui import QTextDocument
        from PyQt5.QtPrintSupport import QPrinter

        from ..render import render

        content = self.lib.content(note.id)
        t = self.lib.topics.get(note.topic_id)
        title = note.display_title(content, t.name if t else "")
        safe = re.sub(r'[\\/:*?"<>|]', "_", title).strip()[:60] or "未命名"
        path, _ = QFileDialog.getSaveFileName(self, "导出为 PDF", f"{safe}.pdf", "PDF (*.pdf)")
        if not path:
            return
        out = Path(path)
        try:
            check_export_destination(self.lib, out)
        except OSError as failure:
            error(self, "导出失败", str(failure))
            return
        doc = QTextDocument()
        doc.setHtml(render(content, self.lib.root, for_print=True))
        doc.setDocumentMargin(0)
        printer = QPrinter(QPrinter.HighResolution)
        printer.setOutputFormat(QPrinter.PdfFormat)
        printer.setPageMargins(16, 16, 16, 16, QPrinter.Millimeter)
        try:
            with export_output(out) as temp:
                printer.setOutputFileName(str(temp))
                doc.print_(printer)
                with temp.open("rb") as generated:
                    if generated.read(5) != b"%PDF-":
                        raise OSError("没有生成 PDF，请换个位置再试。")
        except Exception as e:
            error(self, "导出失败", f"写入 PDF 时出错。\n{e}")
            return
        self._toast(f"已导出 {out.name}")

    def set_sort(self, mode: str):
        if mode == getattr(self, "sort_mode", "updated"):
            return
        try:
            self.settings.set("sort_mode", mode)
        except OSError:
            self._sync_sort_menu()
            self._toast("笔记排序未能保存，请检查设置目录后重试", 6000)
            return
        with self.undoable("切换排序", state_keys=("sort_mode",)):
            self._apply_sort(mode)

    def _apply_sort(self, mode: str):
        """真正换排序方式（撤销栈恢复界面状态时也走这里，不再记录一遍）。"""
        self.sort_mode = mode
        self._reload_notes(animate=True, preserve_scroll=True)

    def _sync_sort_menu(self):
        labels = {"updated": "最近更新", "created": "最近创建", "title": "标题"}
        for act in self.sort_menu.actions():
            act.setChecked(act.data() == self.sort_mode)
        label = labels.get(self.sort_mode, "最近更新")
        self.btn_sort.setText(label)
        self.btn_sort.setToolTip(f"排序：{label}")

    def set_theme(self, mode: str) -> None:
        """切换浅色 / 深色 / 跟随系统，立即生效并记住选择。"""
        self.workspace.clear_transition()
        apply_theme(QApplication.instance(), resolve_theme(mode))
        self.settings.set("theme_mode", mode)
        if self._theme_group:
            for act in self._theme_group.actions():
                act.setChecked(act.data() == mode)
        self._sync_chrome_icons()
        self.note_list.viewport().update()
        self.topic_list.viewport().update()
        self.editor.refresh_theme()
        self.update()

    def trash_topics_dialog(self):
        """回收站里的主题：恢复（连同笔记）或彻底删除。"""
        from .dialogs import TrashTopicsDialog

        trash_ids = {t.id for t in self.lib.topics.values() if t.state == "trash"}
        note_ids = [n.id for n in self.lib.notes.values() if n.topic_id in trash_ids]
        with self.undoable("整理已删除的主题", note_ids=note_ids, topic_ids=trash_ids):
            dlg = TrashTopicsDialog(self, self.lib)
            dlg.exec_()
            changed = dlg.changed
        if changed:
            self.refresh_topics()
            self._reload_notes(animate=True)

    def show_about(self, *, owner=None):
        from timodesk import __version__

        from .dialogs import AboutDialog

        AboutDialog(owner if owner is not None else self, self.lib, __version__).exec_()

    def _restore_geometry(self):
        try:
            geo = self.settings.get("window_geometry")
            if geo:
                from PyQt5.QtCore import QByteArray

                self.restoreGeometry(QByteArray.fromBase64(str(geo).encode()))
        except Exception:
            pass
        # 换过显示器 / 拔掉外接屏后，上次的位置可能落在屏幕外，捡回来
        if not self._on_screen():
            self.resize(METRICS["size.workW"], METRICS["size.workH"])
            self._center_on_screen()

    def _on_screen(self) -> bool:
        rect = self.frameGeometry()
        for scr in QApplication.screens():
            avail = scr.availableGeometry()
            inter = avail.intersected(rect)
            if inter.width() >= 160 and inter.height() >= 120:
                return True
        return False

    def _center_on_screen(self):
        scr = QApplication.primaryScreen()
        if scr is None:
            return
        avail = scr.availableGeometry()
        self.move(avail.center() - self.rect().center())

    def _save_geometry(self):
        try:
            self.settings.set("window_geometry", bytes(self.saveGeometry().toBase64()).decode())
        except Exception:
            pass

    def closeEvent(self, e):  # noqa: N802
        keep_running = self.tray is not None and not self._quitting
        if not self.save_now():
            e.ignore()
            return
        try:
            self.lib.save()
        except OSError as exc:
            self._save_failed(exc)
            e.ignore()
            return
        if not keep_running and getattr(self, "autosync", None) is not None:
            self.autosync.stop()
        if not self._restore_pending:
            self._save_geometry()
            self._save_view()
        if keep_running:
            e.ignore()
            self.hide()
            return
        super().closeEvent(e)

    # ---------------- 无边框窗口 ----------------
    def toggle_maximized(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self.title_bar.sync_max_button()
        self._apply_frame()

    def _apply_frame(self):
        if not hasattr(self, "title_bar"):
            return
        framed = not (self.isMaximized() or self.isFullScreen())
        inset = WINDOW_BORDER if framed else 0
        bottom = WINDOW_RADIUS if framed else 0
        layout = self.centralWidget().layout()
        if layout.getContentsMargins() != (inset, inset, inset, bottom):
            layout.setContentsMargins(inset, inset, inset, bottom)
        self.update()

    def paintEvent(self, event):  # noqa: N802
        if not hasattr(self, "navigation_rail"):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect())
        framed = not (self.isMaximized() or self.isFullScreen())
        if framed:
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            painter.fillRect(rect, Qt.transparent)
            painter.fillPath(rounded_outline(rect, WINDOW_RADIUS), QColor(C["window_border"]))
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            rect = rect.adjusted(WINDOW_BORDER, WINDOW_BORDER, -WINDOW_BORDER, -WINDOW_BORDER)
        radius = WINDOW_RADIUS - WINDOW_BORDER if framed else 0
        surface = rounded_outline(rect, radius)
        painter.fillPath(surface, QColor(C["canvas"]))
        title_bottom = self.title_bar.geometry().bottom() + 1
        painter.save()
        painter.setClipRect(QRectF(0, 0, self.width(), title_bottom))
        painter.fillPath(surface, QColor(C["card"]))
        painter.restore()
        rail_right = self.navigation_rail.width() + (WINDOW_BORDER if framed else 0)
        painter.setClipRect(QRectF(0, title_bottom, rail_right, self.height() - title_bottom))
        painter.fillPath(surface, QColor(C["paper_alt"]))

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._apply_frame()
        rail = getattr(self, "navigation_rail", None)
        document = getattr(self, "document_page", None)
        if rail is not None and document is not None:
            compact = self.width() < 960
            width = 174 if compact else METRICS["size.rail"]
            if rail.width() != width:
                rail.setFixedWidth(width)
                self.title_bar.brand.setFixedWidth(width - METRICS["size.stroke"])
                inset = 19 if compact else 30
                document.widget().layout().setContentsMargins(inset, 15, inset - 1, 18)
        if hasattr(self, "notice"):
            self.notice.reposition()

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if self._restore_pending:
            # 静默登录到唤回之间可能同步过笔记库，首次显示时按当前数据恢复。
            self._restore_pending = False
            self._restore_view()
        self._enable_native_resize()
        self._apply_frame()
        self.title_bar.sync_max_button()
        if not getattr(self, "_focused_initial_page", False):
            self._focused_initial_page = True
            if self.workspace.currentWidget() is self.document_page:
                self.editor.focus_document()
            else:
                self._focus_library()

    def changeEvent(self, e):  # noqa: N802
        if e.type() == QEvent.WindowStateChange:
            QTimer.singleShot(0, self._on_window_state)
        super().changeEvent(e)

    def _on_window_state(self):
        if hasattr(self, "title_bar"):
            self.title_bar.sync_max_button()
        self._apply_frame()

    def _enable_native_resize(self):
        if sys.platform != "win32":
            return
        # Qt removes the sizing frame from frameless windows. Restore its
        # resize behavior while WM_NCCALCSIZE keeps the whole surface self-drawn.
        user32 = ctypes.windll.user32
        hwnd = wintypes.HWND(int(self.winId()))
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        if not style & WS_THICKFRAME:
            user32.SetWindowLongW(hwnd, GWL_STYLE, style | WS_THICKFRAME)
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_RECALCULATE_FRAME)

    def _hit_border(self, pos: QPoint) -> int:
        """鼠标在窗口边缘时返回 Win32 命中码，交给系统处理缩放。"""
        w, h = self.width(), self.height()
        x, y = pos.x(), pos.y()
        edge, corner = RESIZE_BORDER, RESIZE_CORNER
        left, right = x < edge, x >= w - edge
        top, bottom = y < edge, y >= h - edge
        if (top and x < corner) or (left and y < corner):
            return HTTOPLEFT
        if (top and x >= w - corner) or (right and y < corner):
            return HTTOPRIGHT
        if (bottom and x < corner) or (left and y >= h - corner):
            return HTBOTTOMLEFT
        if (bottom and x >= w - corner) or (right and y >= h - corner):
            return HTBOTTOMRIGHT
        if left:
            return HTLEFT
        if right:
            return HTRIGHT
        if top:
            return HTTOP
        if bottom:
            return HTBOTTOM
        return 0

    def nativeEvent(self, eventType, message):  # noqa: N802
        if eventType not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return super().nativeEvent(eventType, message)
        try:
            msg = wintypes.MSG.from_address(int(message))
        except Exception:  # noqa: BLE001
            return super().nativeEvent(eventType, message)
        if msg.message == WM_NCCALCSIZE:
            return True, 0
        if msg.message == WM_NCHITTEST and not (self.isMaximized() or self.isFullScreen()):
            screen = wintypes.POINT(
                ctypes.c_short(msg.lParam & 0xffff).value,
                ctypes.c_short((msg.lParam >> 16) & 0xffff).value,
            )
            if ctypes.windll.user32.ScreenToClient(wintypes.HWND(msg.hWnd), ctypes.byref(screen)):
                scale = self.devicePixelRatioF()
                pos = QPoint(int(screen.x // scale), int(screen.y // scale))
                if self.rect().contains(pos):
                    hit = self._hit_border(pos)
                    if hit:
                        return True, hit
        return super().nativeEvent(eventType, message)


def _stamp() -> str:
    import time

    return time.strftime("%Y%m%d_%H%M%S")
