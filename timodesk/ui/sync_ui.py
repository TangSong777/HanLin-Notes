"""Notes 云同步：首次配对，之后由一个按钮或后台定时器触发。"""
from __future__ import annotations

import socket

from PyQt5.QtCore import Qt, QThread
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from .dialogs import InputDialog, confirm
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
        super().__init__(parent, title)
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
    def __init__(self, parent, settings, lib, *, credential_path=None):
        super().__init__(parent, "云同步")
        self.settings = settings
        self.lib = lib
        self.credential_path = credential_path
        self.restored = False
        self.paired = False
        self.body.setStyleSheet("""
            QLabel#FieldHeading { font-size: 17px; }
            QLabel#FieldLabel { font-size: 15px; }
            QLineEdit, QPushButton { font-size: 15px; }
        """)

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(24, 16, 24, 18)
        lay.setSpacing(10)
        self.state = QLabel("正在检查配对…", objectName="FieldHeading")
        lay.addWidget(self.state)
        self.detail = QLabel("", objectName="FieldLabel")
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)

        self.pair_fields = QWidget()
        fields = QVBoxLayout(self.pair_fields)
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(6)
        config = self.settings.get("sync") or {}
        fields.addWidget(QLabel("服务器地址", objectName="FieldLabel"))
        self.server = QLineEdit(config.get("serverUrl") or DEFAULT_SERVER)
        fields.addWidget(self.server)
        fields.addWidget(QLabel("Authenticator 六位动态验证码", objectName="FieldLabel"))
        self.code = QLineEdit()
        self.code.setMaxLength(32)
        self.code.setEchoMode(QLineEdit.Password)
        self.code.returnPressed.connect(self._pair)
        fields.addWidget(self.code)
        lay.addWidget(self.pair_fields)
        self.pair_fields.hide()

        self.enc_row = QWidget()
        enc = QHBoxLayout(self.enc_row)
        enc.setContentsMargins(0, 0, 0, 0)
        enc.setSpacing(8)
        self.enc_state = QLabel("端到端加密：检查中…", objectName="FieldLabel")
        self.enc_state.setWordWrap(True)
        enc.addWidget(self.enc_state, 1)
        self.btn_enc = _button("启用加密", "Plain")
        self.btn_enc.setAutoDefault(False)
        self.btn_enc.clicked.connect(self._toggle_encryption)
        enc.addWidget(self.btn_enc)
        lay.addWidget(self.enc_row)
        self._enc_on = False

        privacy = QLabel("自动同步间隔 10 分钟，可在设置关闭。切换本地库前会备份正文和附件。"
                         "换设备时先配对，再输入同一个同步密码。", objectName="FieldLabel")
        privacy.setWordWrap(True)
        lay.addWidget(privacy)
        lay.addStretch(1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.primary = _button("立即同步", "Primary")
        self.primary.setFixedWidth(106)
        self.primary.setAutoDefault(False)
        self.primary.clicked.connect(self._activate)
        footer.addWidget(self.primary)
        lay.addLayout(footer)
        self.setFixedSize(500, 432)
        self.add_edge()
        factory = self._factory()
        self._run(lambda: factory().paired, self._show_state)
        self._refresh_encryption()

    def _refresh_encryption(self, enabled=None) -> None:
        if enabled is None:
            try:
                enabled = self._factory()().encryption_enabled
            except Exception:  # noqa: BLE001 - 读不到凭据就按未启用显示
                enabled = False
        self._enc_on = bool(enabled)
        if enabled:
            self.enc_state.setText("端到端加密：已启用 · 服务器只保存密文")
            self.btn_enc.setText("关闭加密")
        else:
            self.enc_state.setText("端到端加密：未启用 · 服务器能读到笔记内容")
            self.btn_enc.setText("启用加密")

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
        if not self.paired:
            self.detail.setText("先完成配对，再设置端到端加密。")
            return
        factory = self._factory()
        if self._enc_on:
            if not confirm(self, "关闭端到端加密",
                           "关闭之后新上传的内容是明文，服务器可以读到。"
                           "已经传上去的密文不会自动变回明文。", ok_text="仍要关闭"):
                return
            try:
                factory().disable_encryption()
            except Exception as exc:  # noqa: BLE001
                self.detail.setText(describe_error(exc))
                return
            self._refresh_encryption(False)
            self.detail.setText("已关闭端到端加密。")
            return
        password = self._ask_password()
        if not password:
            return
        try:
            factory().enable_encryption(password)
        except Exception as exc:  # noqa: BLE001
            self.detail.setText(describe_error(exc))
            return
        self._refresh_encryption(True)
        self.detail.setText("已启用端到端加密，下次同步开始上传密文。请记牢这个密码：忘了就解不开云端数据。")

    def _factory(self):
        from ..sync import SyncClient, SyncConfig
        endpoint = self.server.text().strip() or DEFAULT_SERVER
        device = (self.settings.get("sync") or {}).get("deviceName") or socket.gethostname()
        root, credentials = self.lib.root, self.credential_path
        return lambda: SyncClient(SyncConfig(endpoint, device, credentials), data_dir=root)

    def _show_state(self, paired):
        self.paired = bool(paired)
        automatic = bool((self.settings.get("sync") or {}).get("autoSync", True))
        self.state.setText(("自动同步已开启" if automatic else "自动同步已关闭") if paired else "尚未配对")
        self.pair_fields.setVisible(not paired)
        self.primary.setText("立即同步" if paired else "配对")
        if paired:
            automated = getattr(self.parentWidget(), "autosync", None)
            self.detail.setText(automated.last_status if automated and automated.last_status else "等待首次同步。")
        else:
            self.detail.setText("输入手机 Authenticator 上显示的当前验证码。")
            self.code.setFocus(Qt.OtherFocusReason)

    def _activate(self):
        if self.paired:
            self._sync()
        else:
            self._pair()

    def _run(self, job, done, message="正在处理…"):
        self.detail.setText(message)
        self.pair_fields.setEnabled(False)
        self.primary.setEnabled(False)

        def complete(result):
            self.pair_fields.setEnabled(True)
            self.primary.setEnabled(True)
            done(result)

        def failed(exc):
            self.pair_fields.setEnabled(True)
            self.primary.setEnabled(True)
            if type(exc).__name__ == "AuthError":
                self._show_state(False)
            self.detail.setText(describe_error(exc))

        self._start(job, complete, failed)

    def _pair(self):
        code, server = self.code.text().strip(), self.server.text().strip() or DEFAULT_SERVER
        if not code:
            self.detail.setText("请输入 Authenticator 的六位动态验证码。")
            return
        factory = self._factory()
        self.code.clear()

        def done(_result):
            config = dict(self.settings.get("sync") or {})
            config.update(enabled=True, serverUrl=server)
            config.setdefault("autoSync", True)
            self.settings.update({"sync": config})
            self._show_state(True)
            self.detail.setText("配对成功。" if not config["autoSync"] else "配对成功，每 10 分钟自动同步。")

        self._run(lambda: factory().pair(code), done, "正在配对…")

    def _sync(self):
        from ..autosync import status_text
        factory = self._factory()

        def done(result):
            self.detail.setText(status_text(result))
            if result.get("state") in ("pulled", "merged"):
                self.restored = True
                self.accept()

        self._run(lambda: factory().sync_once(), done, "正在同步…")
