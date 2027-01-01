"""寒淋笔记（HanLin-Notes）启动入口。"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

from PyQt5.QtCore import QCoreApplication, QEvent, QEventLoop, QFileSystemWatcher, Qt, QTimer
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from .activation import preferred_data_dir
from .instance import LibraryInstance
from .render import warm_up as _warm_up_render
from .secrets import SecretVault, current_vault, use_vault
from .settings import Settings
from .startup import StartupEntry
from .vault import Vault as DataVault, VaultError
from .store import Library
from .ui.main_window import MainWindow
from .ui.theme import apply_theme
from .ui.hover_tip import HoverTips
from .ui.title_bar import BrandPanel, FramelessDialog, app_icon
from .ui.dialogs import InputDialog, VaultDialog, confirm, error, info
from .ui.tray import TrayIcon

from . import __version__

APP_NAME = "寒淋笔记"
APP_VERSION = __version__


def data_dir() -> Path:
    """便携优先：程序目录/Data；不可写时退到用户目录。"""
    d = preferred_data_dir()
    from .sync import local_restore_pending

    if local_restore_pending(d):
        return d
    try:
        d.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=d):
            pass
        return d
    except Exception:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        alt = base / "HanLinNotes"
        legacy = base / "TimoDesktop"
        if not alt.exists() and legacy.exists():
            try:
                legacy.rename(alt)      # 旧版本的用户目录，搬过来
            except OSError:
                pass
        alt.mkdir(parents=True, exist_ok=True)
        return alt


def _install_excepthook(root: Path) -> None:
    """windowed 模式没有控制台，未捕获异常写进 Data/error.log。"""
    log = root / "error.log"

    state = {"shown": False}

    def hook(tp, val, tb):
        import os as _os
        import traceback
        from datetime import datetime

        text = "".join(traceback.format_exception(tp, val, tb))
        try:
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}]\n{text}")
        except Exception:  # noqa: BLE001
            pass
        # windowed 模式用户看不到任何东西，至少给个提示（防递归：只弹一次）
        if not state["shown"] and not _os.environ.get("TIMO_NO_DIALOG"):
            state["shown"] = True
            try:
                from PyQt5.QtWidgets import QApplication

                app = QApplication.instance()
                if app is not None:
                    from .ui.dialogs import error

                    error(
                        app.activeWindow(),
                        "出了点问题",
                        f"操作没有完成：{val}\n\n详细信息已记录在：\n{log}",
                    )
            except Exception:  # noqa: BLE001
                pass
        sys.__excepthook__(tp, val, tb)

    sys.excepthook = hook


def _schedule_delete(paths: list[str]) -> None:
    """安装器把删除自己的活儿交给主程序：等安装包退出后再删掉它。"""
    if not paths:
        return
    import threading
    import time

    def work(p: Path) -> None:
        for _ in range(60):
            try:
                if not p.exists():
                    return
                p.unlink()
                return
            except OSError:
                time.sleep(0.5)

    for item in paths:
        threading.Thread(target=work, args=(Path(item),), daemon=True).start()


class WelcomeDialog(FramelessDialog):
    """首次打开时确认创建本地笔记库。"""

    def __init__(self, parent=None, *, resident=False):
        super().__init__(parent, "欢迎使用寒淋笔记")
        self.setWindowTitle("欢迎使用寒淋笔记")
        self.setFixedSize(660, 398)
        split = QHBoxLayout(self.body)
        split.setContentsMargins(1, 0, 1, 1)
        split.setSpacing(0)
        split.addWidget(BrandPanel())
        lay = QVBoxLayout()
        lay.setContentsMargins(30, 24, 30, 23)
        lay.setSpacing(10)
        split.addLayout(lay, 1)
        lay.addWidget(QLabel("打开笔记库", objectName="WelcomeTitle"))
        desc = QLabel(
            "笔记保存在这台电脑上，可以离线编辑。创建笔记库后，可在设置中开启云同步。",
            objectName="WelcomeDesc",
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)
        lay.addStretch(1)

        btn_start = QPushButton("开始使用", objectName="WelcomePrimary")
        btn_start.setDefault(True)
        btn_start.clicked.connect(self.accept)
        lay.addWidget(btn_start)

        quit_row = QHBoxLayout()
        quit_row.addWidget(QLabel("数据保存在此电脑", objectName="WelcomeSub"))
        quit_row.addStretch(1)
        b = QPushButton("返回托盘" if resident else "退出", objectName="Link")
        b.setAutoDefault(False)
        b.setFlat(True)
        b.clicked.connect(self.reject)
        quit_row.addWidget(b)
        lay.addLayout(quit_row)

        self.add_edge()


def recover_library(lib, notify: bool = True) -> bool:
    """仅在已留档且可以验证备份时自动恢复索引。"""
    from .backup import list_all, recover_index
    from .ui.dialogs import info

    if not lib.broken_index:
        return False
    try:
        items = list_all(lib.root)
        if not items:
            return False
        latest = max(items, key=lambda item: item["mtime"])
        recover_index(lib, latest["path"])
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning("自动恢复索引未完成 (%s)", type(exc).__name__)
        return False
    if notify:
        info(None, "笔记索引已恢复", f"已从 {latest['name']} 恢复索引，保留了本机的笔记正文。")
    return True


def resolve_theme_mode(mode: str) -> str:
    """light / dark / system → 实际生效的 light|dark。"""
    from .ui.theme import resolve

    return resolve(mode)


def _schedule_backup(lib) -> None:
    """启动时库已落盘。工作线程只用路径，避免和主线程同时访问可编辑对象。"""
    from .backup import BackupChanged, create_saved, need_full

    root = lib.root
    completed = False

    def run():
        nonlocal completed
        try:
            full = need_full(root)
            try:
                create_saved(root, include_attachments=full)
            except BackupChanged:
                create_saved(root, include_attachments=full)
            completed = True
        except (OSError, ValueError) as exc:
            import logging

            logging.getLogger(__name__).warning("自动备份未完成 (%s)", type(exc).__name__)

    worker = threading.Thread(target=run, name="HanLinNotesBackup")

    def finish():
        worker.join()
        if not completed:
            # 例如压缩期间用户开始编辑。退出时草稿已保存，再从稳定的磁盘状态补做。
            run()

    worker.start()
    QCoreApplication.instance().aboutToQuit.connect(finish)


def run():
    if sys.platform == "win32":
        # 显式的应用标识：任务栏、通知和托盘按这个名字分组，不沿用别的程序留下的图标缓存
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HanLin.Notes.Desktop")
        except Exception:
            pass
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    hover_tips = HoverTips(app)
    app.installEventFilter(hover_tips)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName("")
    app.setOrganizationName("HanLin-Notes")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    root = data_dir()
    _install_excepthook(root)
    # 字体要在生成 QSS 之前定下来，否则样式表里写的是旧字体
    from .ui.theme import set_reading_size, set_text_font
    from .ui.motion import configure as configure_motion

    apply_theme(app, "light")
    app.setWindowIcon(app_icon())

    args = list(sys.argv[1:])
    delete_targets: list[str] = []
    if "--delete" in args:
        i = args.index("--delete")
        if i + 1 < len(args):
            delete_targets.append(args[i + 1])
            del args[i : i + 2]
    # 尽早开始，避免被欢迎对话框等模态窗口挡住
    _schedule_delete(delete_targets)

    cli = next((str(Path(a).resolve()) for a in args if a and Path(a).exists()), "")
    silent = "--silent" in args and not cli
    instance = LibraryInstance(root, app)
    ownership = instance.start(None if silent else cli)
    if ownership != "primary":
        if ownership == "busy" and not silent:
            error(None, "无法打开笔记库", "笔记库正由另一个实例使用，暂时无法唤出窗口。请稍后重试。")
        return 0 if ownership == "forwarded" else 1
    try:
        from .sync import local_restore_pending, recover_local_restore

        from .backup import recover_interrupted

        try:
            if local_restore_pending(root):
                recover_local_restore(root)
            recover_interrupted(root)
        except Exception as exc:
            if not silent:
                error(None, "笔记恢复尚未完成", str(exc))
            return 1
        # Keep secondary launches lightweight, and let Python finish a pending
        # Markdown initialization before unloading the packaged interpreter.
        threading.Thread(target=_warm_up_render, name="HanLinMarkdownWarmup").start()
        settings = Settings(root)
        vault = SecretVault(settings)
        use_vault(vault)
        set_text_font(settings.get("font_family", "宋体"))
        set_reading_size(settings.get("reading_size", 16))
        configure_motion(animations=settings.get("animations_enabled", True),
                         wheel_multiplier=settings.get("wheel_multiplier", 1.0))
        apply_theme(app, resolve_theme_mode(settings.get("theme_mode", "light")))
        return _run_primary(app, root, settings, instance, silent=silent)
    finally:
        instance.close()


def _maybe_encrypt_passwords(lib, vault) -> None:
    """库里有明文账号密码时提醒一次，由用户决定要不要立刻加密。"""
    try:
        count = lib.plaintext_password_count()
    except Exception:
        return
    if not count:
        return
    if vault.enabled:
        # 已经设过解析密码却还有明文（迁移中断、或手工改过 library.json）：
        # 这时候只能先解锁再补加密，绝不能再走「设置密码」覆盖掉原来的校验值
        dlg = VaultDialog(None, vault, VaultDialog.MODE_UNLOCK) if not vault.unlocked else None
        if dlg is not None and dlg.exec_() != QDialog.Accepted:
            return
        changed = lib.seal_passwords(vault)
        if changed:
            info(None, "已经加密", f"又加密了 {changed} 条账号密码。")
        return
    if not confirm(
        None,
        "账号密码还是明文",
        f"库里有 {count} 条账号笔记的密码以明文存在 library.json 里，"
        "任何能打开数据目录的程序都读得到，云同步也会原样上传。\n\n"
        "现在设一个解析密码把它们加密吗？账号名和备注不受影响，仍然直接可见。",
        ok_text="设置并加密",
        cancel_text="以后再说",
    ):
        return
    dlg = VaultDialog(None, vault, VaultDialog.MODE_CREATE)
    if dlg.exec_() != QDialog.Accepted:
        return
    changed = lib.seal_passwords(vault)
    info(None, "已经加密", f"{changed} 条账号密码改成密文保存了，「查看」时要输入解析密码。")


def _unlock_data_vault(data_vault: DataVault) -> bool:
    """取消解锁时由调用方决定退出或返回托盘。"""
    if not data_vault.enabled() or data_vault.unlocked:
        return True
    for _ in range(3):
        dlg = InputDialog(
            None,
            "解锁数据",
            "整库密码",
            placeholder="这个库开了整库加密，输入整库密码才能打开",
            password=True,
        )
        dlg.setWindowTitle("寒淋笔记 · 解锁数据")
        if dlg.exec_() != QDialog.Accepted:
            return False
        try:
            data_vault.unlock(dlg.value or "")
            return True
        except VaultError:
            error(None, "解不开", "整库密码不对，再试一次。")
    return False


def _watch_update_request(root, tray):
    if not (root / ".hanlin-portable").is_file():
        return
    request = root / ".hanlin-exit"
    watcher = QFileSystemWatcher(tray)
    parent = QFileSystemWatcher(tray)
    parent.addPath(str(root.parent))
    retry = QTimer(tray)
    retry.setInterval(400)
    identity = None

    def check():
        nonlocal identity
        # Windows 可能继续跟踪被移开的旧目录。父目录事件用于辨认同路径的新库。
        try:
            current = root.stat().st_ino
        except OSError:
            retry.start()
            return
        if identity != current and watcher.directories():
            watcher.removePaths(watcher.directories())
        identity = current
        watching = bool(watcher.directories()) or watcher.addPath(str(root))
        if not request.is_file():
            if watching:
                retry.stop()
            else:
                retry.start()
            return
        win = tray.window
        if QApplication.activeModalWidget() is not None or (win is not None and win.autosync.running()):
            retry.start()
            return
        try:
            request.unlink()
        except OSError:
            retry.start()
            return
        tray.quit_app()

    watcher.directoryChanged.connect(check)
    parent.directoryChanged.connect(check)
    retry.timeout.connect(check)
    QTimer.singleShot(0, check)


def _await_open(lib, tray, instance):
    """等待用户主动打开，期间继续接收托盘菜单、单实例请求和便携版退出信号。"""
    loop = QEventLoop()
    requested = False

    def activate():
        nonlocal requested
        dialog = QApplication.activeModalWidget()
        if dialog is not None:
            dialog.raise_()
            dialog.activateWindow()
            return
        requested = True
        loop.quit()

    tray.open_requested.connect(activate)
    tray.quit_requested.connect(loop.quit)
    tray.show()
    instance.set_handler(lambda path: tray.show_window())
    try:
        while True:
            if not requested:
                loop.exec_()
            if not requested:
                return False
            requested = False
            if _prepare_library(lib, resident=True):
                return True
    finally:
        tray.open_requested.disconnect(activate)
        tray.quit_requested.disconnect(loop.quit)


def _prepare_library(lib, *, resident):
    if lib.vault.enabled() and not lib.vault.unlocked:
        if not _unlock_data_vault(lib.vault):
            return False
        lib.load()
    elif resident:
        # 等待用户唤回期间文件可能已经解锁，或由其他工具修复。
        lib.load()
    while lib.load_error and not recover_library(lib):
        message = ("索引已损坏，原件已留档。请检查 Data/backup 中的备份与现有笔记是否匹配。"
                   if lib.broken_index else
                   "暂时无法读取 library.json。请检查笔记库目录、访问权限和文件版本。")
        if not confirm(None, "无法打开笔记库", message, ok_text="重新读取",
                       cancel_text="返回托盘" if resident else "退出"):
            return False
        lib.load()
    if lib.bad_files:
        info(
            None,
            "部分笔记读取异常",
            f"有 {len(lib.bad_files)} 个正文文件打不开（可能被删除或用别的程序存成了其他编码），"
            "已尽量读出能读的部分。需要的话可以在「数据与设置 → 备份与恢复」里挑一份备份恢复。",
        )

    if not lib.exists():
        if WelcomeDialog(resident=resident).exec_() != QDialog.Accepted:
            return False
        try:
            lib.save()
        except OSError as exc:
            error(None, "无法创建笔记库", str(exc))
            return False
    return True


def _run_primary(app, root, settings, instance, *, silent=False):
    vault = current_vault()
    app.setQuitOnLastWindowClosed(False)
    tray = TrayIcon(None)
    _watch_update_request(root, tray)
    lib = Library(root)
    locked = lib.vault.enabled() and not lib.vault.unlocked
    if not locked:
        lib.load()
    if locked or lib.load_error or lib.bad_files or not lib.exists():
        ready = _await_open(lib, tray, instance) if silent else _prepare_library(lib, resident=False)
        if not ready:
            tray.detach()
            return 0
        silent = False

    startup = StartupEntry.for_app()
    if startup is not None:
        try:
            with startup.change(settings.get("start_with_windows", True), settings.get("silent_startup", True)):
                pass
        except OSError as exc:
            import logging

            logging.getLogger(__name__).warning("无法更新 Windows 登录启动项：%s", exc)

    backup_pending = False
    try:
        from .backup import due as _backup_due

        backup_pending = bool(lib.notes) and _backup_due(lib)
    except Exception:
        backup_pending = False

    # 默认不自动清理回收站：删数据的事交给用户自己点「清空回收站」。
    # 想开的话在 settings.json 里写 "trash_days": 30 之类。
    purged = 0
    try:
        purged = lib.purge_trash(int(settings.get("trash_days", 0) or 0))
    except Exception:
        purged = 0

    win = MainWindow(lib, startup=startup, silent=silent, settings=settings)
    tray.attach_window(win)
    win.tray = tray
    tray.show()
    if not silent:
        win.show()

    if backup_pending:
        _schedule_backup(lib)

    def prompt_when_visible():
        if win.isVisible():
            _maybe_encrypt_passwords(lib, vault)
        else:
            tray.window_shown.connect(schedule_prompt)

    def schedule_prompt():
        tray.window_shown.disconnect(schedule_prompt)
        QTimer.singleShot(1200, prompt_when_visible)

    QTimer.singleShot(1200, prompt_when_visible)

    def activate_existing(path):
        # 导入入口已移除：再次双击图标只把已有窗口拉出来
        tray.show_window()

    instance.set_handler(activate_existing)
    if purged:
        QTimer.singleShot(1500, lambda: win._toast(f"回收站里 {purged} 条超过 30 天的笔记已清理"))
    result = app.exec_()
    tray.detach()
    win.tray = None
    tray.deleteLater()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    return result


if __name__ == "__main__":
    sys.exit(run())
