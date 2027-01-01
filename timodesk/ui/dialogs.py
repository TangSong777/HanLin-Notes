"""自绘对话框：消息、确认、进度。全部无边框，与主窗口风格一致。"""
from __future__ import annotations

from math import ceil
from pathlib import Path

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QIcon, QTextCharFormat, QTextOption
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QListWidget,
    QListWidgetItem,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
)

from ..secrets import MIN_LENGTH, SecretError
from .hanlin_base import METRICS
from .title_bar import FramelessDialog, app_icon
from .visuals import glyph



def _button(text: str, name: str = "Plain") -> QPushButton:
    b = QPushButton(text)
    b.setObjectName(name)
    b.setCursor(Qt.PointingHandCursor)
    b.setMinimumHeight(METRICS["size.buttonH"])
    return b


class MessageDialog(FramelessDialog):
    def __init__(self, parent, title: str, text: str, ok_text="好", cancel_text=None, *, danger=False):
        super().__init__(parent, title)
        self.ok = False
        screen = parent.screen() if parent is not None else self.screen()
        work = screen.availableGeometry().adjusted(8, 8, -8, -12)
        self.setFixedWidth(min(480, work.width()))

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(28, 22, 28, 20)
        lay.setSpacing(18)

        message = QHBoxLayout()
        message.setSpacing(14)
        symbol = QLabel(objectName="DialogSymbol")
        symbol.setFixedSize(38, 38)
        symbol.setAlignment(Qt.AlignCenter)
        symbol.setPixmap(glyph("attention" if danger else "select", "danger" if danger else "accent_text").pixmap(20))
        message.addWidget(symbol, alignment=Qt.AlignTop)
        body = QTextBrowser()
        body.setFrameShape(QFrame.NoFrame)
        body.setStyleSheet("QTextBrowser { background: transparent; border: none; }")
        body.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body.setFocusPolicy(Qt.ClickFocus)
        body.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        body.setPlainText(text)
        body.document().setDocumentMargin(0)
        body.document().setTextWidth(max(1, self.width() - 110))
        height = ceil(body.document().size().height()) + 2
        body.setFixedHeight(max(38, min(260, work.height() - 156, height)))
        message.addWidget(body, 1)
        lay.addLayout(message)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        cancel = _button(cancel_text) if cancel_text else None
        if cancel is not None:
            cancel.clicked.connect(self.reject)
            row.addWidget(cancel)
        ok = _button(ok_text, "Danger" if danger else "Primary")
        ok.clicked.connect(self._accept)
        default = cancel if cancel is not None else ok
        default.setDefault(True)
        default.setFocus()
        row.addWidget(ok)
        lay.addLayout(row)

        self.adjustSize()
        center = parent.frameGeometry().center() if parent is not None else work.center()
        if parent is not None and not parent.isWindow():
            center = parent.mapToGlobal(parent.rect().center())
        self.move(QPoint(
            max(work.left(), min(center.x() - self.width() // 2, work.right() + 1 - self.width())),
            max(work.top(), min(center.y() - self.height() // 2, work.bottom() + 1 - self.height())),
        ))
        self.add_edge()

    def _accept(self):
        self.ok = True
        self.accept()


class ProgressDialog(FramelessDialog):
    def __init__(self, parent, title: str, text: str):
        super().__init__(parent, title)
        self._canceled = False

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(28, 22, 28, 20)
        lay.setSpacing(14)

        self.label = QLabel(text)
        self.label.setWordWrap(True)
        header = QHBoxLayout()
        header.addWidget(self.label, 1)
        self.progress_count = QLabel(objectName="FieldLabel")
        header.addWidget(self.progress_count)
        lay.addLayout(header)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.setRange(0, 100)
        lay.addWidget(self.bar)

        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_cancel = _button("取消", "Link")
        self.btn_cancel.setMinimumHeight(26)
        self.btn_cancel.clicked.connect(self._cancel)
        row.addWidget(self.btn_cancel)
        lay.addLayout(row)

        self.setFixedWidth(460)
        self.add_edge()

    def _cancel(self):
        self._canceled = True
        self.label.setText("正在取消…")

    def was_canceled(self) -> bool:
        return self._canceled

    def set_progress(self, done: int, total: int, text: str | None = None):
        self.bar.setMaximum(max(1, total))
        self.bar.setValue(done)
        self.progress_count.setText(f"{done} / {total}" if total else "")
        if text:
            self.label.setText(text)


def info(parent, title: str, text: str, ok_text="好") -> None:
    MessageDialog(parent, title, text, ok_text).exec_()


def confirm(parent, title: str, text: str, ok_text="继续", cancel_text="取消", *, danger=False) -> bool:
    d = MessageDialog(parent, title, text, ok_text, cancel_text, danger=danger)
    d.exec_()
    return d.ok


def error(parent, title: str, text: str) -> None:
    MessageDialog(parent, title, text, "好").exec_()


class ReminderDialog(FramelessDialog):
    """设置提醒时间：快捷按钮 + 日期 + 时间。"""

    def __init__(self, parent, when=None, has_reminder: bool = False):
        from datetime import datetime, timedelta

        super().__init__(parent, "设置提醒")
        from PyQt5.QtCore import QDate, QTime
        from PyQt5.QtWidgets import QDateEdit, QHBoxLayout, QLabel, QPushButton, QTimeEdit

        if isinstance(when, str):  # 兼容直接传 ISO 字符串
            from ..store import from_iso

            when = from_iso(when)
        base = when or (datetime.now() + timedelta(hours=1))
        self.cleared = False
        self.result_when: datetime | None = None

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(14)

        tip = QLabel("到时间后会从右下角弹出提醒。", objectName="FieldLabel")
        lay.addWidget(tip)

        quick = QHBoxLayout()
        quick.setSpacing(8)
        now = datetime.now()
        for label, target in (
            ("一小时后", now + timedelta(hours=1)),
            ("今天 20:00", now.replace(hour=20, minute=0, second=0, microsecond=0)),
            ("明天 9:00", (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)),
        ):
            b = QPushButton(label)
            b.setObjectName("Plain")
            b.clicked.connect(lambda _=False, t=target: self._set(t))
            quick.addWidget(b)
        quick.addStretch(1)
        lay.addLayout(quick)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.date = QDateEdit()
        self.date.setCalendarPopup(True)
        calendar = self.date.calendarWidget()
        for day in (Qt.Saturday, Qt.Sunday):
            calendar.setWeekdayTextFormat(day, QTextCharFormat())
        for name, text in (("qt_calendar_prevmonth", "‹"), ("qt_calendar_nextmonth", "›")):
            button = calendar.findChild(QToolButton, name)
            if button is not None:
                button.setIcon(QIcon())
                button.setText(text)
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.setDate(QDate(base.year, base.month, base.day))
        self.time = QTimeEdit()
        self.time.setDisplayFormat("HH:mm")
        self.time.setTime(QTime(base.hour, base.minute))
        row.addWidget(self.date, 2)
        row.addWidget(self.time, 1)
        row.addStretch(1)
        lay.addLayout(row)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        if has_reminder:
            b_clear = QPushButton("删除提醒")
            b_clear.setObjectName("Danger")
            b_clear.clicked.connect(self._clear)
            btns.addWidget(b_clear)
        btns.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.setObjectName("Plain")
        b_cancel.clicked.connect(self.reject)
        b_ok = QPushButton("确定")
        b_ok.setObjectName("Primary")
        b_ok.clicked.connect(self._accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        lay.addLayout(btns)
        lay.addStretch(1)

        self.setMinimumWidth(420)
        self.adjustSize()
        self.add_edge()

    def _set(self, dt):
        from PyQt5.QtCore import QDate, QTime

        self.date.setDate(QDate(dt.year, dt.month, dt.day))
        self.time.setTime(QTime(dt.hour, dt.minute))

    def _accept(self):
        from datetime import datetime

        d = self.date.date()
        t = self.time.time()
        self.result_when = datetime(d.year(), d.month(), d.day(), t.hour(), t.minute())
        self.accept()

    def _clear(self):
        self.cleared = True
        self.result_when = None
        self.accept()


class InputDialog(FramelessDialog):
    """自绘的单行输入框。"""

    def __init__(self, parent, title: str, label: str, text: str = "", placeholder: str = "",
                 *, normalize=None, invalid_message: str = "", password: bool = False):
        super().__init__(parent, title)
        self.value = None
        self._normalize = normalize
        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(10)

        lab = QLabel(label, objectName="FieldLabel")
        lab.setWordWrap(True)
        lay.addWidget(lab)

        self.edit = QLineEdit()
        lab.setBuddy(self.edit)
        self.edit.setAccessibleName(label)
        self.edit.setText(text)
        self.edit.selectAll()
        if placeholder:
            self.edit.setPlaceholderText(placeholder)
        if password:
            self.edit.setEchoMode(QLineEdit.Password)
        self.edit.returnPressed.connect(self._ok)
        lay.addWidget(self.edit)
        self._error = QLabel(invalid_message, objectName="SeriesSettingsError")
        self._error.setWordWrap(True)
        self._error.hide()
        lay.addWidget(self._error)
        self.edit.textChanged.connect(self._error.hide)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        b_cancel = _button("取消")
        b_cancel.setMinimumWidth(METRICS["size.buttonW"])
        b_cancel.setAutoDefault(False)
        b_cancel.clicked.connect(self.reject)
        b_ok = _button("确定", "Primary")
        b_ok.setMinimumWidth(METRICS["size.buttonW"])
        b_ok.setDefault(True)
        b_ok.clicked.connect(self._ok)
        row.addWidget(b_cancel)
        row.addWidget(b_ok)
        lay.addLayout(row)

        if self.settings_frame:
            self.setFixedWidth(min(420, self.settings_work_area().width()))
        else:
            self.setMinimumWidth(420)
        self.adjustSize()
        self.add_edge()
        self.edit.setFocus()

    def _ok(self):
        text = self.edit.text().strip()
        if not text:
            return
        if self._normalize is not None:
            text = self._normalize(text)
            if text is None:
                self._error.show()
                self.adjustSize()
                self.edit.setFocus()
                return
        self.value = text
        self.accept()


class VaultDialog(FramelessDialog):
    """账号密码的解析密码：解锁 / 首次设置 / 修改。

    密码本身不保存，只在解锁期间留在内存里；`settings.json` 只存校验值。
    """

    MODE_UNLOCK = "unlock"
    MODE_CREATE = "create"
    MODE_CHANGE = "change"

    def __init__(self, parent, vault, mode: str = MODE_UNLOCK, *, reason: str = ""):
        titles = {
            self.MODE_UNLOCK: "输入解析密码",
            self.MODE_CREATE: "设置解析密码",
            self.MODE_CHANGE: "修改解析密码",
        }
        super().__init__(parent, titles.get(mode, "解析密码"))
        self.vault = vault
        self.mode = mode
        # 修改模式：只校验旧口令，换密钥由调用方在重加密之后做
        self.old_password = ""
        self.new_password = ""
        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(10)

        if reason:
            hint = QLabel(reason, objectName="DialogText")
            hint.setWordWrap(True)
            lay.addWidget(hint)

        if mode in (self.MODE_UNLOCK, self.MODE_CHANGE):
            lay.addWidget(QLabel("当前解析密码", objectName="FieldLabel"))
            self.old_edit = QLineEdit()
            self.old_edit.setAccessibleName("当前解析密码")
            self.old_edit.setEchoMode(QLineEdit.Password)
            self.old_edit.setPlaceholderText("输入解析密码")
            lay.addWidget(self.old_edit)

        if mode in (self.MODE_CREATE, self.MODE_CHANGE):
            lay.addWidget(QLabel("新的解析密码", objectName="FieldLabel"))
            self.new_edit = QLineEdit()
            self.new_edit.setAccessibleName("新的解析密码")
            self.new_edit.setEchoMode(QLineEdit.Password)
            self.new_edit.setPlaceholderText(f"至少 {MIN_LENGTH} 位，别和别处重复")
            lay.addWidget(self.new_edit)
            lay.addWidget(QLabel("再输一次", objectName="FieldLabel"))
            self.confirm_edit = QLineEdit()
            self.confirm_edit.setAccessibleName("确认新的解析密码")
            self.confirm_edit.setEchoMode(QLineEdit.Password)
            lay.addWidget(self.confirm_edit)
            tip = QLabel(
                "这个密码只用来解开本机的账号密码，丢了就再也解不开——"
                "请记在你能找回来的地方。",
                objectName="AccountTip",
            )
            tip.setWordWrap(True)
            lay.addWidget(tip)

        self._error = QLabel("", objectName="SeriesSettingsError")
        self._error.setWordWrap(True)
        self._error.hide()
        lay.addWidget(self._error)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        b_cancel = _button("取消")
        b_cancel.setMinimumWidth(METRICS["size.buttonW"])
        b_cancel.setAutoDefault(False)
        b_cancel.clicked.connect(self.reject)
        b_ok = _button("确定", "Primary")
        b_ok.setMinimumWidth(METRICS["size.buttonW"])
        b_ok.setDefault(True)
        b_ok.clicked.connect(self._ok)
        row.addWidget(b_cancel)
        row.addWidget(b_ok)
        lay.addLayout(row)

        self.setMinimumWidth(440)
        self.adjustSize()
        self.add_edge()
        self.old_edit.setFocus() if hasattr(self, "old_edit") else self.new_edit.setFocus()

    def _fail(self, text: str) -> None:
        self._error.setText(text)
        self._error.show()

    def _ok(self) -> None:
        try:
            if self.mode == self.MODE_UNLOCK:
                if not self.vault.unlock(self.old_edit.text()):
                    self._fail("解析密码不对，再试一次。")
                    return
            elif self.mode == self.MODE_CREATE:
                new = self.new_edit.text()
                if len(new) < MIN_LENGTH:
                    self._fail(f"至少 {MIN_LENGTH} 位。")
                    return
                if new != self.confirm_edit.text():
                    self._fail("两次输入不一致。")
                    return
                try:
                    self.vault.set_password(new)
                except SecretError as exc:
                    self._fail(str(exc))
                    return
            else:
                new = self.new_edit.text()
                if len(new) < MIN_LENGTH:
                    self._fail(f"至少 {MIN_LENGTH} 位。")
                    return
                if new != self.confirm_edit.text():
                    self._fail("两次输入不一致。")
                    return
                old = self.old_edit.text()
                if not self.vault.verify(old):
                    self._fail("原解析密码不对，再试一次。")
                    return
                # 换密钥本身交给调用方：它要先拿旧密钥把已有密文解出来，
                # 换完再重新加密，否则旧密文就永久解不开了。
                self.old_password = old
                self.new_password = new
        except SecretError as exc:
            self._fail(str(exc))
            return
        self.accept()


class BackupDialog(FramelessDialog):
    """备份列表：立即备份、从备份恢复。"""

    def __init__(self, parent, lib):
        super().__init__(parent, "备份与恢复", settings_frame=True)
        self.lib = lib
        self.restored = False
        work = self.settings_work_area()
        self.setFixedSize(min(574, work.width()), min(456, work.height()))

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(20, 12, 20, 12)
        lay.setSpacing(10)

        tip = QLabel(
            "每次启动最多每天自动备份一次，只保留最近 7 份。备份包含笔记正文与库结构，不含图片附件。",
            objectName="FieldLabel",
        )
        tip.setWordWrap(True)
        lay.addWidget(tip)

        header = QHBoxLayout()
        header.addWidget(QLabel("备份记录", objectName="FieldHeading"))
        header.addStretch(1)
        b_now = _button("立即备份", "Plain")
        b_now.clicked.connect(self._make_now)
        b_now.setAutoDefault(False)
        header.addWidget(b_now)
        lay.addLayout(header)

        self.list = QListWidget()
        self.list.setObjectName("BackupList")
        self.list.setMouseTracking(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lay.addWidget(self.list, 1)

        status_row = QHBoxLayout()
        self.status = QLabel(objectName="FieldLabel")
        self.status.setWordWrap(True)
        status_row.addWidget(self.status, 1)
        b_open = _button("打开备份目录", "Link")
        b_open.clicked.connect(self._open_dir)
        b_open.setAutoDefault(False)
        status_row.addWidget(b_open)
        lay.addLayout(status_row)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        b_close = _button("关闭", "Plain")
        b_close.clicked.connect(self.accept)
        b_close.setDefault(True)
        row.addWidget(b_close)
        self.b_restore = _button("恢复所选", "Primary")
        self.b_restore.setAutoDefault(False)
        self.b_restore.clicked.connect(self._restore)
        row.addWidget(self.b_restore)
        lay.addLayout(row)
        self._reload()

    def _reload(self):
        from PyQt5.QtWidgets import QListWidgetItem

        from .. import backup

        self.list.clear()
        items = backup.list_all(self.lib.root)
        for it in items:
            size = it["size"] / 1024
            label = it["name"]
            for pre in ("hanlin-backup-", "timo-backup-"):
                label = label.replace(pre, "")
            label = label.replace(".zip", "")
            text = f"{label}    ·    {it['mtime']:%m-%d %H:%M}    ·    {size:.0f} KB"
            row = QListWidgetItem(text)
            row.setData(0x0100, str(it["path"]))
            self.list.addItem(row)
        if items:
            self.list.setCurrentRow(0)
        self.b_restore.setEnabled(bool(items))
        self.status.setText(f"共 {len(items)} 份备份。" if items else "还没有备份。")

    def _make_now(self):
        from .. import backup

        try:
            p = backup.create(self.lib)
        except Exception as e:
            self.status.setText(f"备份失败：{e}")
            return
        self._reload()
        self.status.setText(f"已备份到 {p.name}")

    def _restore(self):
        from .. import backup
        from ..app import _unlock_data_vault

        item = self.list.currentItem()
        if item is None:
            return
        path = item.data(0x0100)
        if not confirm(self, "恢复备份", "当前库会被这份备份覆盖（覆盖前会先备份一次现状）。\n确定继续吗？", "恢复"):
            return
        try:
            if not backup.restore(self.lib, path, unlock=_unlock_data_vault):
                return
        except Exception as e:
            error(self, "恢复失败", str(e))
            return
        # 备份里可能带着解析密码的校验值，恢复后要让内存里的 vault 跟上，
        # 否则「查看密码」会以为这个库还没设过解析密码
        from ..secrets import SecretVault, use_vault
        from ..settings import Settings

        use_vault(SecretVault(Settings(self.lib.root)))
        self.restored = True
        self.accept()

    def _open_dir(self):
        from .. import backup
        import os

        d = backup.backup_dir(self.lib.root)
        try:
            os.startfile(str(d))
        except Exception:
            pass


class SettingsDialog(FramelessDialog):
    """系列设置。字段留在对话框内，保存时一起写入。"""

    def __init__(self, parent, settings, theme_mode: str, sort_mode: str, section_index=0, *, startup=None):
        super().__init__(parent, "设置", settings_frame=True)
        from PyQt5.QtWidgets import (
            QBoxLayout,
            QCheckBox,
            QScrollArea,
            QTabWidget,
            QWidget,
        )
        from .theme import ChoiceBox, SettingsSpinBox, available_text_fonts

        self.setWindowTitle("寒淋笔记 · 设置")
        self.settings = settings
        self.startup = startup
        self.theme_changed = False
        self._orig_theme = theme_mode or "light"
        work_area = self.settings_work_area()
        width = max(1, min(METRICS["size.settingsW"], work_area.width()))
        self.setFixedSize(width, max(1, min(METRICS["size.settingsH"], work_area.height())))

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        surface = QFrame(objectName="SeriesSettingsContent")
        content = QVBoxLayout(surface)
        content.setContentsMargins(20, 12, 20, 0)
        content.setSpacing(0)
        tabs = QTabWidget(objectName="SeriesSettingsTabs")
        tabs.setProperty("compact", width < 370)
        tabs.tabBar().setExpanding(False)
        tabs.tabBar().setCursor(Qt.PointingHandCursor)
        tabs.setAccessibleName("设置分类")
        content.addWidget(tabs)
        lay.addWidget(surface, 1)

        def section(title: str):
            scroll = QScrollArea(objectName="SeriesSettingsScroll")
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            page = QWidget(objectName="SeriesSettingsPage")
            fields = QVBoxLayout(page)
            fields.setContentsMargins(0, 12, 4, 8)
            fields.setSpacing(10)
            scroll.setWidget(page)
            tabs.addTab(scroll, title)
            return fields

        def group(page, title: str):
            panel = QFrame(objectName="SeriesSettingsCard")
            fields = QVBoxLayout(panel)
            fields.setContentsMargins(14, 10, 14, 12)
            fields.setSpacing(8)
            fields.addWidget(QLabel(title, objectName="FieldHeading"))
            page.addWidget(panel)
            return fields

        def field(layout, label: str, widget, *, wide=False) -> None:
            caption = QLabel(label, objectName="SettingName")
            caption.setBuddy(widget)
            widget.setAccessibleName(label)
            if wide or width < METRICS["size.formStack"]:
                layout.addWidget(caption)
                layout.addWidget(widget)
            else:
                row = QHBoxLayout()
                row.setSpacing(12)
                row.addWidget(caption, 1)
                widget.setFixedWidth(METRICS["size.fieldW"])
                row.addWidget(widget)
                layout.addLayout(row)

        general = section("常规")
        appearance = section("外观")
        data = section("数据")
        about = section("关于")

        theme_options = group(appearance, "主题和动画")
        self.cmb_theme = ChoiceBox()
        for key, text in (("light", "浅色"), ("dark", "深色"), ("system", "跟随系统")):
            self.cmb_theme.addItem(text, key)
        idx = max(0, self.cmb_theme.findData(theme_mode or "light"))
        self.cmb_theme.setCurrentIndex(idx)
        field(theme_options, "颜色主题", self.cmb_theme)
        self.chk_animations = QCheckBox("启用界面动画")
        self.chk_animations.setChecked(bool(settings.get("animations_enabled", True)))
        theme_options.addWidget(self.chk_animations)

        reading = group(appearance, "正文显示")
        self.cmb_font = ChoiceBox()
        for label, family in available_text_fonts():
            self.cmb_font.addItem(label, family)
        self.cmb_font.setCurrentIndex(
            max(0, self.cmb_font.findData(settings.get("font_family", "宋体")))
        )
        field(reading, "正文字体", self.cmb_font)
        self.spin_font_size = SettingsSpinBox()
        self.spin_font_size.setRange(METRICS["settings.size.min"], METRICS["settings.size.max"])
        self.spin_font_size.setSuffix(" px")
        try:
            size = int(settings.get("reading_size", METRICS["settings.size.default"]))
        except (TypeError, ValueError, OverflowError):
            size = METRICS["settings.size.default"]
        self.spin_font_size.setValue(size)
        field(reading, "正文字号", self.spin_font_size)
        appearance.addStretch(1)

        if startup is not None:
            launch = group(general, "启动")
            self.chk_start_with_windows = QCheckBox("登录 Windows 后自动启动寒淋笔记")
            self.chk_start_with_windows.setChecked(bool(settings.get("start_with_windows", True)))
            launch.addWidget(self.chk_start_with_windows)
            self.chk_silent_startup = QCheckBox("静默启动到托盘")
            self.chk_silent_startup.setChecked(bool(settings.get("silent_startup", True)))
            self.chk_silent_startup.setEnabled(self.chk_start_with_windows.isChecked())
            self.chk_start_with_windows.toggled.connect(self.chk_silent_startup.setEnabled)
            launch.addWidget(self.chk_silent_startup)

        listing = group(general, "笔记列表")
        self.cmb_sort = ChoiceBox()
        for key, text in (("updated", "最近更新"), ("created", "最近创建"), ("title", "标题")):
            self.cmb_sort.addItem(text, key)
        self.cmb_sort.setCurrentIndex(max(0, self.cmb_sort.findData(sort_mode or "created")))
        field(listing, "默认排序", self.cmb_sort)
        mouse = group(general, "滚动")
        self.cmb_wheel = ChoiceBox()
        for multiplier, label in ((0.5, "慢速 · 50%"), (0.75, "较慢 · 75%"), (1.0, "标准 · 100%"),
                                  (1.25, "较快 · 125%"), (1.5, "快速 · 150%"), (2.0, "高速 · 200%")):
            self.cmb_wheel.addItem(label, multiplier)
        idx = self.cmb_wheel.findData(settings.get("wheel_multiplier", 1.0))
        self.cmb_wheel.setCurrentIndex(idx if idx >= 0 else self.cmb_wheel.findData(1.0))
        field(mouse, "鼠标滚轮速度", self.cmb_wheel)
        general.addStretch(1)

        storage = group(data, "数据文件夹")
        path = QLineEdit(str(settings.root.resolve()))
        path.setReadOnly(True)
        path.setAccessibleName("数据文件夹")
        path.setToolTip(path.text())
        storage.addWidget(path)
        if parent is not None:
            open_data = _button("打开数据文件夹")
            backups = _button("本地备份…")
            open_data.clicked.connect(parent.open_data_dir)
            backups.clicked.connect(lambda: parent.backup_dialog(owner=self))
            available = width - 2 * (20 + 14) - 24
            direction = (QBoxLayout.LeftToRight if open_data.sizeHint().width() + backups.sizeHint().width() + 8 <= available
                         else QBoxLayout.TopToBottom)
            data_actions = QBoxLayout(direction)
            data_actions.setSpacing(8)
            data_actions.addWidget(open_data, alignment=Qt.AlignLeft)
            data_actions.addWidget(backups, alignment=Qt.AlignLeft)
            if direction == QBoxLayout.LeftToRight:
                data_actions.addStretch(1)
            storage.addLayout(data_actions)

        sync = group(data, "云同步")
        self.chk_auto_sync = QCheckBox("每 10 分钟自动云同步")
        self.chk_auto_sync.setChecked(bool((settings.get("sync") or {}).get("autoSync", True)))
        sync.addWidget(self.chk_auto_sync)
        sync_hint = QLabel("配对后生效。关闭后仍可手动同步。", objectName="FieldLabel")
        sync_hint.setWordWrap(True)
        sync.addWidget(sync_hint)
        if parent is not None:
            sync_open = _button("云同步…")
            sync_open.clicked.connect(lambda: parent.open_sync_dialog(owner=self))
            sync.addWidget(sync_open, alignment=Qt.AlignLeft)

        trash = group(data, "回收站")
        self.spin_trash = SettingsSpinBox()
        self.spin_trash.setRange(0, 3650)
        try:
            days = int(settings.get("trash_days", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            days = 0
        self.spin_trash.setValue(max(0, min(3650, days)))
        self.spin_trash.setSuffix(" 天")
        self.spin_trash.setSpecialValueText("不自动清理")
        field(trash, "自动清理周期", self.spin_trash)

        hint = QLabel(
            "设定天数后，程序启动时会永久删除超过该期限的回收站笔记。",
            objectName="FieldLabel",
        )
        hint.setWordWrap(True)
        trash.addWidget(hint)
        data.addStretch(1)

        from .. import __version__

        product = group(about, "寒淋笔记")
        product.addWidget(QLabel(f"版本 {__version__}", objectName="FieldLabel"))
        if parent is not None:
            details = _button("快捷键与库统计…")
            details.clicked.connect(lambda: parent.show_about(owner=self))
            product.addWidget(details, alignment=Qt.AlignLeft)
        about.addStretch(1)

        footer = QFrame(objectName="SeriesSettingsFooter")
        actions = QVBoxLayout(footer)
        actions.setContentsMargins(20, 10, 20, 12)
        actions.setSpacing(8)
        self.message = QLabel("", objectName="SeriesSettingsError")
        self.message.setWordWrap(True)
        self.message.hide()
        actions.addWidget(self.message)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        cancel = _button("取消")
        cancel.setMinimumWidth(METRICS["size.buttonW"])
        cancel.setFixedHeight(METRICS["size.buttonH"])
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        done = _button("保存", "Primary")
        done.setMinimumWidth(METRICS["size.buttonW"])
        done.setFixedHeight(METRICS["size.buttonH"])
        done.setDefault(True)
        done.clicked.connect(self.accept)
        btns.addWidget(done)
        actions.addLayout(btns)
        lay.addWidget(footer)

        self.cmb_theme.currentIndexChanged.connect(self._on_theme)
        tabs.setCurrentIndex(section_index)
        tabs.tabBar().setFocus()

    def _on_theme(self, _idx: int) -> None:
        self.theme_changed = self.cmb_theme.currentData() != self._orig_theme

    def apply(self) -> None:
        sync = dict(self.settings.get("sync") or {})
        sync["autoSync"] = self.chk_auto_sync.isChecked()
        values = {
            "theme_mode": self.cmb_theme.currentData(),
            "font_family": self.cmb_font.currentData(),
            "reading_size": self.spin_font_size.value(),
            "animations_enabled": self.chk_animations.isChecked(),
            "wheel_multiplier": self.cmb_wheel.currentData(),
            "trash_days": int(self.spin_trash.value()),
            "sort_mode": self.cmb_sort.currentData(),
            "sync": sync,
        }
        if self.startup is None:
            self.settings.update(values)
            return
        enabled = self.chk_start_with_windows.isChecked()
        values["start_with_windows"] = enabled
        values["silent_startup"] = self.chk_silent_startup.isChecked()
        with self.startup.change(enabled, values["silent_startup"]):
            self.settings.update(values)

    def accept(self) -> None:
        try:
            self.apply()
        except OSError as exc:
            self.message.setText("无法保存设置，请检查权限后重试。")
            details = str(exc)
            self.message.setToolTip(details)
            self.message.setAccessibleDescription(details)
            self.message.show()
            return
        super().accept()


class AboutDialog(FramelessDialog):
    """关于：版本、数据统计、快捷键。"""

    SHORTCUTS = [
        ("Ctrl+N", "新建笔记"),
        ("Ctrl+Shift+N", "新建主题"),
        ("Ctrl+F", "搜索全部笔记（光标在正文里则在本篇内查找）"),
        ("Ctrl+,", "打开设置"),
        ("Ctrl+S", "立即保存"),
        ("Ctrl+E", "在分屏和阅读间切换"),
        ("Alt+←", "从文档返回笔记库"),
        ("Ctrl+B / I / K", "粗体、斜体、插入链接"),
        ("Ctrl+Shift+T", "待办清单"),
        ("Esc", "关闭查找条"),
        ("双击标题栏", "最大化 / 还原"),
    ]

    def __init__(self, parent, lib, version: str):
        super().__init__(parent, "关于", settings_frame=True)
        from PyQt5.QtWidgets import QScrollArea, QWidget

        work = self.settings_work_area()
        self.setFixedSize(min(520, work.width()), min(540, work.height()))

        shell = QVBoxLayout(self.body)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        scroll = QScrollArea(objectName="SeriesSettingsScroll")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        shell.addWidget(scroll, 1)
        page = QWidget(objectName="SeriesSettingsPage")
        scroll.setWidget(page)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 12, 20, 12)
        lay.setSpacing(10)

        title = QLabel("寒淋笔记", objectName="AboutTitle")
        lay.addWidget(title)

        sub = QLabel(f"版本 {version}", objectName="FieldLabel")
        lay.addWidget(sub)

        notes = [n for n in lib.notes.values() if n.state != "trash"]
        topics = [t for t in lib.topics.values() if t.state != "trash"]
        chars = sum(len(lib.content(n.id)) for n in notes)
        att = len([p for p in lib.attachments_dir.glob("*") if p.is_file()]) if lib.attachments_dir.exists() else 0

        stat = QLabel(
            f"{len(topics)} 个主题 · {len(notes)} 条笔记 · {att} 个附件 · 约 {chars:,} 字",
            objectName="LibraryStats",
        )
        stat.setWordWrap(True)
        lay.addWidget(stat)

        lab = QLabel("快捷键", objectName="SideSection")
        lay.addWidget(lab)
        for key, desc in self.SHORTCUTS:
            row = QHBoxLayout()
            row.setSpacing(10)
            k = QLabel(key, objectName="KeyCap")
            k.setFixedWidth(120)
            row.addWidget(k)
            d = QLabel(desc, objectName="FieldLabel")
            d.setWordWrap(True)
            row.addWidget(d, 1)
            lay.addLayout(row)

        lay.addStretch(1)
        footer = QFrame(objectName="SeriesSettingsFooter")
        bottom = QHBoxLayout(footer)
        bottom.setContentsMargins(20, 10, 20, 12)
        path = QLabel(f"数据目录：{Path(lib.root).resolve()}", objectName="FieldLabel")
        path.setToolTip(str(lib.root))
        path.setMinimumWidth(10)
        bottom.addWidget(path, 1)
        btn = _button("关闭", "Primary")
        btn.setMinimumWidth(METRICS["size.buttonW"])
        btn.setDefault(True)
        btn.clicked.connect(self.accept)
        bottom.addWidget(btn)
        shell.addWidget(footer)


class TrashTopicsDialog(FramelessDialog):
    """已删除的主题：恢复（连同当初一起进回收站的笔记）或彻底删除。"""

    def __init__(self, parent, lib):
        super().__init__(parent, "已删除的主题")
        from PyQt5.QtWidgets import QListWidget

        self.lib = lib
        self.changed = False
        self.setFixedSize(500, 430)

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(12)

        tip = QLabel(
            "删掉的主题会先放在这里。恢复时，当初跟着它一起进回收站的笔记也会回到这个主题。",
            objectName="FieldLabel",
        )
        tip.setWordWrap(True)
        lay.addWidget(tip)

        self.empty = QLabel("没有已删除的主题。", objectName="EmptyHint")
        lay.addWidget(self.empty)

        self.list = QListWidget()
        self.list.setObjectName("TrashTopicList")
        self.list.setMouseTracking(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemDoubleClicked.connect(lambda _=None: self._restore())
        lay.addWidget(self.list, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_restore = QPushButton("恢复所选")
        self.btn_restore.setObjectName("Primary")
        self.btn_purge = QPushButton("彻底删除")
        self.btn_purge.setObjectName("Danger")
        btn_close = QPushButton("关闭")
        btn_close.setObjectName("Link")
        for b in (self.btn_restore, self.btn_purge):
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.btn_restore.clicked.connect(self._restore)
        self.btn_purge.clicked.connect(self._purge)
        btn_close.clicked.connect(self.reject)
        row.addWidget(self.btn_restore)
        row.addWidget(self.btn_purge)
        row.addStretch(1)
        row.addWidget(btn_close)
        lay.addLayout(row)

        self._reload()

    def _reload(self) -> None:
        from PyQt5.QtWidgets import QListWidgetItem

        self.list.clear()
        topics = self.lib.trashed_topics()
        for t in topics:
            cnt = self.lib.topic_note_count(t.id)
            when = (t.deleted_at or "")[:10]
            item = QListWidgetItem(f"{t.name}      {cnt} 条笔记      删除于 {when}")
            item.setData(Qt.UserRole, t.id)
            self.list.addItem(item)
        if topics:
            self.list.setCurrentRow(0)
        self.list.setVisible(bool(topics))
        self.empty.setVisible(not topics)
        self.btn_restore.setEnabled(bool(topics))
        self.btn_purge.setEnabled(bool(topics))

    def _restore(self) -> None:
        item = self.list.currentItem()
        if not item:
            return
        n = self.lib.restore_topic(item.data(Qt.UserRole))
        self.changed = True
        self._reload()
        info(self, "已恢复", f"主题已恢复，带回 {n} 条笔记。" if n else "主题已恢复。")

    def _purge(self) -> None:
        item = self.list.currentItem()
        if not item:
            return
        tid = item.data(Qt.UserRole)
        t = self.lib.topics.get(tid)
        if not t:
            return
        cnt = self.lib.topic_note_count(tid)
        if not confirm(
            self,
            "彻底删除主题",
            f"「{t.name}」及其中 {cnt} 条笔记会被永久删除，无法恢复。",
            ok_text="彻底删除",
            danger=True,
        ):
            return
        n = self.lib.purge_topic(tid)
        self.changed = True
        self._reload()
        info(self, "已删除", f"主题与 {n} 条笔记已永久删除。")


class DuplicatesDialog(FramelessDialog):
    """列出正文重复的笔记，勾选要移到回收站的条目。"""

    def __init__(self, parent, lib, groups) -> None:
        super().__init__(parent, "查找重复笔记")
        self.lib = lib
        self.groups = groups
        self._to_delete: list[str] = []
        self.setFixedSize(640, 500)

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(10)

        head = QLabel("下面的笔记正文完全相同，勾选的会被移到回收站。")
        head.setObjectName("FieldLabel")
        head.setWordWrap(True)
        lay.addWidget(head)

        self.tree = QTreeWidget()
        self.tree.setMouseTracking(True)
        self.tree.setObjectName("DupeTree")
        self.tree.setHeaderLabels(["笔记", "主题", "时间"])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        lay.addWidget(self.tree, 1)

        self.count_label = QLabel("")
        self.count_label.setObjectName("FieldLabel")
        lay.addWidget(self.count_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        btn_all = _button("全选重复项", "Plain")
        btn_all.clicked.connect(self._check_all)
        btn_none = _button("全不选", "Plain")
        btn_none.clicked.connect(self._uncheck_all)
        row.addWidget(btn_all)
        row.addWidget(btn_none)
        row.addStretch(1)
        cancel = _button("取消", "Link")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.btn_ok = _button("移到回收站", "Danger")
        self.btn_ok.clicked.connect(self._accept)
        row.addWidget(self.btn_ok)
        lay.addLayout(row)

        self._fill()
        self.tree.itemChanged.connect(self._on_item_changed)
        self._refresh_count()
        self.add_edge()

    # --- 构建 ---------------------------------------------------------
    def _fill(self) -> None:
        for group in self.groups:
            first = group[0]
            title = first.display_title(self.lib.content(first.id))
            top = QTreeWidgetItem([f"{len(group)} 条重复 · {title}", "", ""])
            top.setFlags(Qt.ItemIsEnabled)
            self.tree.addTopLevelItem(top)
            for i, note in enumerate(group):
                topic = self.lib.topics.get(note.topic_id)
                child = QTreeWidgetItem(
                    [
                        note.display_title(self.lib.content(note.id)),
                        topic.name if topic else "（未分类）",
                        (note.created_at or "")[:10],
                    ]
                )
                child.setData(0, Qt.UserRole, note.id)
                child.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
                # 默认保留最早的一条，其余勾上
                child.setCheckState(0, Qt.Unchecked if i == 0 else Qt.Checked)
                top.addChild(child)
            top.setExpanded(True)

    # --- 交互 ---------------------------------------------------------
    def _iter_items(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                yield top.child(j)

    def _on_item_changed(self, _item, _col) -> None:
        self._refresh_count()

    def _check_all(self) -> None:
        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(1, top.childCount()):
                top.child(j).setCheckState(0, Qt.Checked)
        self.tree.blockSignals(False)
        self._refresh_count()

    def _uncheck_all(self) -> None:
        self.tree.blockSignals(True)
        for item in self._iter_items():
            item.setCheckState(0, Qt.Unchecked)
        self.tree.blockSignals(False)
        self._refresh_count()

    def _refresh_count(self) -> None:
        n = sum(1 for item in self._iter_items() if item.checkState(0) == Qt.Checked)
        self.btn_ok.setText(f"移到回收站（{n} 条）" if n else "移到回收站")
        self.btn_ok.setEnabled(n > 0)
        if not n:
            self.count_label.setText("没有勾选任何笔记")
        else:
            # 每组至少要留一条
            warn = False
            for i in range(self.tree.topLevelItemCount()):
                top = self.tree.topLevelItem(i)
                if top.childCount() and all(
                    top.child(j).checkState(0) == Qt.Checked for j in range(top.childCount())
                ):
                    warn = True
                    break
            self.count_label.setText(
                "提示：有一组的笔记被全部勾选，删除后这组内容只存在于回收站里。"
                if warn
                else f"已勾选 {n} 条"
            )

    def _accept(self) -> None:
        self._to_delete = [
            item.data(0, Qt.UserRole) for item in self._iter_items() if item.checkState(0) == Qt.Checked
        ]
        if not self._to_delete:
            return
        self.accept()

    def to_delete(self) -> list[str]:
        return list(self._to_delete)

class HistoryDialog(FramelessDialog):
    """一条笔记的历史版本：左边挑时间，右边看内容，可以恢复到某一版。"""

    def __init__(self, parent, lib, note_id: str):
        super().__init__(parent, "历史版本")
        from ..render import render

        self.lib = lib
        self.note_id = note_id
        self.restored = False
        self._render = render
        note = lib.notes.get(note_id)
        title = note.display_title(lib.content(note_id)) if note else "笔记"

        self.setFixedSize(780, 540)
        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(26, 20, 26, 20)
        lay.setSpacing(10)

        tip = QLabel(
            f"「{title}」改动过的版本都在这里，越靠上越新。"
            "恢复会把笔记换成选中的那一版，恢复后还能按 Ctrl+Z 撤回。",
            objectName="FieldLabel",
        )
        tip.setWordWrap(True)
        lay.addWidget(tip)

        self.empty = QLabel("这条笔记还没有历史版本（改过正文之后才会留档）。", objectName="EmptyHint")
        lay.addWidget(self.empty)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.list = QListWidget(objectName="HistoryList")
        self.list.setMouseTracking(True)
        self.list.setFixedWidth(228)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._show_version)
        body.addWidget(self.list)
        self.preview = QTextBrowser(objectName="HistoryPreview")
        from .theme import READING_SIZE, reading_font

        self.preview.setFont(reading_font(self.preview.font(), READING_SIZE))
        self.preview.setOpenLinks(False)
        body.addWidget(self.preview, 1)
        lay.addLayout(body, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_restore = QPushButton("恢复这一版")
        self.btn_restore.setObjectName("Primary")
        self.btn_restore.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.btn_restore.clicked.connect(self._restore)
        btn_close = QPushButton("关闭")
        btn_close.setObjectName("Link")
        btn_close.clicked.connect(self.reject)
        row.addWidget(self.btn_restore)
        row.addStretch(1)
        row.addWidget(btn_close)
        lay.addLayout(row)

        self._fill()
        self.add_edge()

    def _fill(self) -> None:
        from datetime import datetime

        from ..store import parse_iso

        self.versions = self.lib.history.versions(self.note_id)
        self.list.clear()
        for v in self.versions:
            ts = parse_iso(v.at)
            when = datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S") if ts else v.at[:16]
            label = f"{when}  ·  {v.chars} 字"
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, v.stamp)
            if v.title:
                it.setToolTip(v.title)
            self.list.addItem(it)
        has = bool(self.versions)
        self.list.setVisible(has)
        self.preview.setVisible(has)
        self.empty.setVisible(not has)
        self.btn_restore.setEnabled(has)
        if has:
            self.list.setCurrentRow(0)
            self._show_version(0)

    def _show_version(self, row: int) -> None:
        if row < 0 or row >= len(getattr(self, "versions", [])):
            self.preview.setHtml("")
            return
        from datetime import datetime

        from ..store import parse_iso

        data = self.lib.history.read(self.note_id, self.versions[row].stamp) or {}
        ts = parse_iso(str(data.get("at") or ""))
        when = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else str(data.get("at") or "")[:19]
        head = f"<p style='color:#86868b;font-size:12px'>{when}</p>"
        self.preview.setHtml(head + self._render(str(data.get("content") or ""), self.lib.root, "（这一版是空的）"))

    def _restore(self) -> None:
        row = self.list.currentRow()
        if row < 0 or row >= len(self.versions):
            return
        data = self.lib.history.read(self.note_id, self.versions[row].stamp)
        if not data:
            return
        self.restore_data = data
        self.restored = True
        self.accept()

    def version_data(self) -> dict | None:
        return getattr(self, "restore_data", None)

