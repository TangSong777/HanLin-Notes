"""同步状态文案，以及合并写盘结束后的窗口恢复。"""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QWidget

sys.path.insert(0, ".")
from timodesk.autosync import AutoSync, status_text
from timodesk.settings import Settings

failures = []


def check(name, cond):
    if cond:
        print(f"  PASS {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name}")


FALLBACK = "暂无法确定同步状态"

check("pushed", status_text({"state": "pushed"}) == "已同步到云端。")
check("pulled", "已备份" in status_text({"state": "pulled"}))
check("same", status_text({"state": "same"}) == "本地和云端已同步。")
check("unpaired", "配对" in status_text({"state": "unpaired"}))
check("diverged 提示会合并", "合并" in status_text({"state": "diverged"}))
merged = status_text({"state": "merged", "merged": "云端新增 1 条", "conflicts": 2})
check("merged 带详情", "云端新增 1 条" in merged)
check("merged 带冲突数", "2 条" in merged)
check("merged 无冲突时不提副本", "副本" not in status_text({"state": "merged", "merged": "x"}))
check("merged 上传失败时显示待重试",
      "云端上传待重试" in status_text({"state": "merged", "pending_upload": True}))
check("去重条数优先", "3 条重复" in status_text({"state": "pushed", "deduplicated": 3}))
check("unknown 有兜底文案", status_text({"state": "unknown"}).startswith(FALLBACK))
check("空输入不崩", status_text(None).startswith(FALLBACK))


class SyncWindowStub(QWidget):
    _quitting = False

    def __init__(self):
        super().__init__()
        self.reloads = 0

    def save_now(self):
        return True

    _flush_save = save_now

    def _reload_library(self):
        self.reloads += 1


def wait_for(condition):
    for _ in range(240):
        if condition():
            return True
        QTest.qWait(10)
    return condition()


app = QApplication.instance() or QApplication(sys.argv[:1])
window = SyncWindowStub()
waiting_to_upload = Event()
allow_upload = Event()


def merge_then_upload(*, before_apply, after_merge):
    before_apply()
    after_merge()
    waiting_to_upload.set()
    allow_upload.wait(4)
    return {"state": "merged"}


with TemporaryDirectory() as temp:
    root = Path(temp)
    settings = Settings(root)
    settings.set("sync", {"enabled": True, "serverUrl": "https://localhost"})
    sync = AutoSync(window, settings, SimpleNamespace(root=root))
    with patch("timodesk.sync.SyncClient", return_value=SimpleNamespace(sync_once=merge_then_upload)):
        sync.check()
        check("等待上传时主窗已启用并重读一次笔记库",
              wait_for(waiting_to_upload.is_set) and window.isEnabled() and window.reloads == 1 and sync.running())
        allow_upload.set()
        check("上传完成不重复刷新编辑器", wait_for(lambda: not sync.running()) and window.reloads == 1)
    sync.stop()

print(f"\n{len(failures)} 项失败" if failures else "\n全部通过")
sys.exit(1 if failures else 0)
