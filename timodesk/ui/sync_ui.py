"""Notes 云同步：首次配对，之后由一个按钮或后台定时器触发。"""
from __future__ import annotations

import socket

from PyQt5.QtCore import Qt, QThread
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .dialogs import InputDialog, confirm
from .hanlin_base import METRICS
from .title_bar import FramelessDialog

DEFAULT_SERVER = "https://sync.yanghanlin.cn"


def _button(text: str, name: str = "Plain"):
    from .dialogs import _button as make

    return make(text, name)


class _Worker(QThread):
    """跑一个阻塞函数；结果由主线程轮询取回，避免跨线程触碰界面。"""

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self.result = None
        self.error = None

    def run(self):  # noqa: D401
        try:
            self.result = self._fn()
        except BaseException as exc:  # noqa: BLE001 - 统一回主线程处理
            self.error = exc


def describe_error(exc: BaseException) -> str:
    """把同步异常翻成一句用户能看懂的话。"""
    name = type(exc).__name__
    text = str(exc) or name
    pairing_errors = {
        "totp_required": "请输入 Authenticator 的六位动态验证码。",
        "totp_invalid": "动态验证码不正确，请核对手机上的当前验证码。",
        "totp_reused": "这个验证码已经用过，请等下一个。",
        "totp_unavailable": "服务器尚未启用动态验证码配对。",
        "bad_code": "服务器尚未启用动态验证码配对。",
        "too_many_failures": "尝试次数过多，请稍后再试。",
    }
    if getattr(exc, "code", None) in pairing_errors:
        return pairing_errors[exc.code]
    if name == "AuthError":
        return f"设备未获授权，请重新配对。\n{text}"
    if name == "ConflictError":
        head = getattr(exc, "remote_head", None)
        hint = f"云端最新版本 {str(head)[:8]}" if head else "云端已有新版本"
        return f"{hint}。已保留本地与云端两份。\n{text}"
    if name == "UnsafeLibraryError":
        return f"库里有明文密码字段，为防止外泄没有上传。请先在笔记里清理。\n{text}"
    if name == "SnapshotUnstable":
        return f"笔记正在改动，快照不稳定，请稍后重试。\n{text}"
    if name == "BusyError":
        return f"库正在被写入或已有同步在跑，请稍后再试。\n{text}"
    if name in ("QuotaError", "TooLargeError"):
        return f"服务端容量不足或单个文件超过上限。\n{text}"
    if name == "BlobVerifyError":
        return f"下载内容校验失败，云端数据可能损坏。\n{text}"
    if name == "NetworkError":
        return f"网络连接失败，请检查服务器地址与网络。\n{text}"
    return text


class OperationDialog(FramelessDialog):
    """Keep the modal window alive while a background operation owns its state."""

    def __init__(self, parent, title):
        super().__init__(parent, title, settings_frame=True)
        self._worker = None

    def reject(self):
        if self._worker is None:
            super().reject()

    def closeEvent(self, event):  # noqa: N802
        if self._worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)

    def _start(self, fn, done, failed):
        if self._worker is not None:
            return
        worker = _Worker(fn, self)
        self._worker = worker
        self._bar.btn_close.setEnabled(False)

        def complete():
            self._worker = None
            self._bar.btn_close.setEnabled(True)
            result, issue = worker.result, worker.error
            worker.deleteLater()
            if issue is None:
                done(result)
            else:
                failed(issue)

        worker.finished.connect(complete)
        worker.start()


class SyncDialog(OperationDialog):
    def __init__(self, parent, settings, lib, *, credential_path=None, autosync=None):
        super().__init__(parent, "云同步")
        self.settings = settings
        self.lib = lib
        self.credential_path = credential_path
        self.autosync = autosync if autosync is not None else getattr(parent, "autosync", None)
        self.restored = False
        self.paired = False
        shell = QVBoxLayout(self.body)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        scroll = QScrollArea(objectName="SeriesSettingsScroll")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page = QWidget(objectName="SeriesSettingsPage")
        page.setStyleSheet("QLabel#FieldLabel, QLineEdit { font-size: 14px; }")
        scroll.setWidget(page)
        shell.addWidget(scroll, 1)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 12, 20, 12)
        lay.setSpacing(10)
        state_card = QFrame(objectName="SeriesSettingsCard")
        state_layout = QVBoxLayout(state_card)
        state_layout.setContentsMargins(14, 10, 14, 12)
        state_layout.setSpacing(8)
        self.state = QLabel("正在检查配对…", objectName="FieldHeading")
        self.state.setWordWrap(True)
        state_layout.addWidget(self.state)
        self.detail = QLabel("", objectName="FieldLabel")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        state_layout.addWidget(self.detail)
        lay.addWidget(state_card)

        self.pair_fields = QFrame(objectName="SeriesSettingsCard")
        fields = QVBoxLayout(self.pair_fields)
        fields.setContentsMargins(14, 10, 14, 12)
        fields.setSpacing(6)
        fields.addWidget(QLabel("设备配对", objectName="FieldHeading"))
        config = self.settings.get("sync") or {}
        fields.addWidget(QLabel("服务器地址", objectName="FieldLabel"))
        self.server = QLineEdit(config.get("serverUrl") or DEFAULT_SERVER)
        self.server.setAccessibleName("服务器地址")
        fields.addWidget(self.server)
        fields.addWidget(QLabel("Authenticator 六位动态验证码", objectName="FieldLabel"))
        self.code = QLineEdit()
        self.code.setAccessibleName("Authenticator 六位动态验证码")
        self.code.setMaxLength(32)
        self.code.setEchoMode(QLineEdit.Password)
        self.code.returnPressed.connect(self._pair)
        fields.addWidget(self.code)
        lay.addWidget(self.pair_fields)
        self.pair_fields.hide()

        self.enc_row = QFrame(objectName="SeriesSettingsCard")
        enc = QHBoxLayout(self.enc_row)
        enc.setContentsMargins(14, 10, 14, 12)
        enc.setSpacing(8)
        self.enc_state = QLabel("端到端加密：检查中…", objectName="FieldLabel")
        self.enc_state.setWordWrap(True)
        enc.addWidget(self.enc_state, 1)
        self.btn_enc = _button("启用加密", "Plain")
        self.btn_enc.setAutoDefault(False)
        self.btn_enc.clicked.connect(self._toggle_encryption)
        enc.addWidget(self.btn_enc)
        lay.addWidget(self.enc_row)
        self.enc_row.hide()
        self._enc_on = False
        self._enc_recovery = False

        privacy = QLabel("自动同步间隔 10 分钟，可在设置关闭。切换本地库前会备份正文和附件。"
                         "换设备时先配对，再输入同一个同步密码。", objectName="FieldLabel")
        privacy.setWordWrap(True)
        lay.addWidget(privacy)
        lay.addStretch(1)
        action_bar = QFrame(objectName="SeriesSettingsFooter")
        footer = QHBoxLayout(action_bar)
        footer.setContentsMargins(20, 10, 20, 12)
        footer.addStretch(1)
        self.primary = _button("立即同步", "Primary")
        self.primary.setFixedWidth(106)
        self.primary.setAutoDefault(False)
        self.primary.clicked.connect(self._activate)
        footer.addWidget(self.primary)
        shell.addWidget(action_bar)
        work = self.settings_work_area()
        self.setFixedSize(min(METRICS["size.syncW"], work.width()), min(METRICS["size.syncH"], work.height()))
        factory = self._factory()

        def load_state():
            client = factory()
            return client.paired, client.encryption_enabled, client.encryption_key_unavailable

        self._run(load_state, lambda state: self._show_state(*state), "正在检查配对…")

    def _refresh_encryption(self, enabled: bool, needs_recovery: bool = False) -> None:
        self._enc_on = bool(enabled)
        self._enc_recovery = bool(needs_recovery)
        if needs_recovery:
            self.enc_state.setText("同步密钥不可用，已暂停同步。")
            self.btn_enc.setText("恢复同步密钥")
        elif enabled:
            self.enc_state.setText("端到端加密：已启用 · 服务器只保存密文")
            self.btn_enc.setText("关闭加密")
        else:
            self.enc_state.setText("端到端加密：未启用 · 服务器能读到笔记内容")
            self.btn_enc.setText("启用加密")
        self.primary.setEnabled(not self.paired or not needs_recovery)

    def _ask_password(self) -> str | None:
        from ..crypto import MIN_PASSWORD

        first = InputDialog(self, "设置同步密码", f"同步密码（至少 {MIN_PASSWORD} 位）",
                            placeholder="换设备同步时输入同一个密码", password=True)
        if not first.exec_() or not first.value:
            return None
        second = InputDialog(self, "确认同步密码", "再输一次", password=True)
        if not second.exec_() or second.value != first.value:
            self.detail.setText("两次输入的密码不一致。")
            return None
        return first.value

    def _toggle_encryption(self) -> None:
        if self._worker is not None:
            return
        if not self.paired:
            self.detail.setText("先完成配对，再设置端到端加密。")
            return
        factory = self._factory()
        if self._enc_on:
            if not confirm(self, "关闭端到端加密",
                           "关闭之后新上传的内容是明文，服务器可以读到。"
                           "已经传上去的密文不会自动变回明文。", ok_text="仍要关闭"):
                return
            def disabled(_):
                self._refresh_encryption(False)
                self.detail.setText("已关闭端到端加密。")

            self._run(lambda: factory().disable_encryption(), disabled)
            return
        recovering = self._enc_recovery
        if recovering:
            dialog = InputDialog(self, "恢复同步密钥", "输入之前设置的同步密码", password=True)
            password = dialog.value if dialog.exec_() else None
        else:
            password = self._ask_password()
        if not password:
            return

        def enabled(_):
            self._refresh_encryption(True)
            self.detail.setText("同步密钥已恢复，可以继续同步。" if recovering
                                else "已启用端到端加密。换设备时需要这个同步密码。")

        self._run(lambda: factory().enable_encryption(password), enabled,
                  "正在校验同步密码…" if recovering else "正在启用端到端加密…")

    def _factory(self):
        from ..sync import SyncClient, SyncConfig
        endpoint = self.server.text().strip() or DEFAULT_SERVER
        device = (self.settings.get("sync") or {}).get("deviceName") or socket.gethostname()
        root, credentials = self.lib.root, self.credential_path
        return lambda: SyncClient(SyncConfig(endpoint, device, credentials), data_dir=root)

    def _show_state(self, paired, encryption_enabled=False, needs_recovery=False):
        self.paired = bool(paired)
        automatic = bool((self.settings.get("sync") or {}).get("autoSync", True))
        self.state.setText(("自动同步已开启" if automatic else "自动同步已关闭") if paired else "尚未配对")
        self.pair_fields.setVisible(not paired)
        self.enc_row.setVisible(paired)
        self.primary.setText("立即同步" if paired else "配对")
        self._refresh_encryption(encryption_enabled, needs_recovery)
        if paired:
            last_status = getattr(self.autosync, "last_status", "")
            self.detail.setText(last_status or "等待首次同步。")
        else:
            self.detail.setText("输入手机 Authenticator 上显示的当前验证码。")
            self.code.setFocus(Qt.OtherFocusReason)

    def _activate(self):
        if self.paired:
            self._sync()
        else:
            self._pair()

    def _run(self, job, done, message="正在处理…"):
        if self._worker is not None:
            return
        self.detail.setText(message)
        self.pair_fields.setEnabled(False)
        self.primary.setEnabled(False)
        self.btn_enc.setEnabled(False)

        def release():
            self.pair_fields.setEnabled(True)
            self.primary.setEnabled(not self.paired or not self._enc_recovery)
            self.btn_enc.setEnabled(True)

        def complete(result):
            release()
            done(result)

        def failed(exc):
            release()
            if type(exc).__name__ == "AuthError":
                self._show_state(False)
            elif getattr(exc, "code", None) == "encryption_key_unavailable":
                self._refresh_encryption(False, True)
            self.detail.setText(describe_error(exc))

        self._start(job, complete, failed)

    def _pair(self):
        if self._worker is not None:
            return
        code, server = self.code.text().strip(), self.server.text().strip() or DEFAULT_SERVER
        if not code:
            self.detail.setText("请输入 Authenticator 的六位动态验证码。")
            return
        factory = self._factory()
        self.code.clear()

        def pair():
            client = factory()
            client.pair(code)
            return client.encryption_enabled, client.encryption_key_unavailable

        def done(encryption_state):
            config = dict(self.settings.get("sync") or {})
            config.update(enabled=True, serverUrl=server)
            config.setdefault("autoSync", True)
            self.settings.update({"sync": config})
            self._show_state(True, *encryption_state)
            self.detail.setText("配对成功。" if not config["autoSync"] else "配对成功，每 10 分钟自动同步。")

        self._run(pair, done, "正在配对…")

    def _sync(self):
        from ..autosync import status_text
        factory = self._factory()

        def done(result):
            message = status_text(result)
            self.detail.setText(message)
            if self.autosync is not None:
                self.autosync.last_status = message
            if result.get("state") in ("pulled", "merged"):
                self.restored = True
                self.accept()

        self._run(lambda: factory().sync_once(), done, "正在同步…")
