# -*- coding: utf-8 -*-
"""library.json 损坏时不崩、能留档、能用备份恢复。"""
import json
import shutil
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

from PyQt5.QtWidgets import QApplication

from timodesk import backup
from timodesk.app import _prepare_library, recover_library
from timodesk.store import Library

ROOT = Path("worklib_rc")
shutil.rmtree(ROOT, ignore_errors=True)
app = QApplication.instance() or QApplication(sys.argv)

ok = 0
fail = 0


def check(name, cond):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS {name}")
    else:
        fail += 1
        print(f"  FAIL {name}")


lib = Library(ROOT).load()
t = lib.add_topic("测试主题")
n = lib.add_note(t.id, "note", title="坏档前的笔记")
lib.set_content(n.id, "内容还在吗")
lib.save()
arch = backup.create(lib)
check("备份已生成", arch.exists())

# 写坏索引
lib.set_content(n.id, "最近编辑的正文")
lib.save()
lib.json_path.write_text("{ 这不是 json", encoding="utf-8")

# 1) 读坏档：不抛异常、留档、空库
lib2 = Library(ROOT).load()
check("读坏档不崩", lib2 is not None)
check("load_error 有值", bool(lib2.load_error))
check("空库启动", len(lib2.notes) == 0)
broken = list(ROOT.glob("library.json.broken-*"))
check("坏档已留档", len(broken) == 1)

# 2) 用最近备份恢复
recovered = recover_library(lib2, notify=False)
check("恢复成功", recovered)
check("笔记回来了", len(lib2.notes) == 1)
check("修复索引保留备份后编辑的正文", lib2.content(next(iter(lib2.notes))) == "最近编辑的正文")
check("主题回来了", len(lib2.topics) == 1)
check("load_error 已清", not lib2.load_error)

# 3) 文件暂时被占用，最近备份少一条笔记。
later = lib2.add_note(t.id, "note", content="备份后新增")
lib2.save()
before = lib2.json_path.read_bytes()
busy = Library(ROOT)
with patch.object(busy, "_load_text", side_effect=PermissionError("占用")):
    busy.load()
    check("占用时禁止套用备份", bool(busy.load_error) and not recover_library(busy, notify=False))
    with patch("timodesk.app.confirm", return_value=False):
        check("取消后不打开可写空库", not _prepare_library(busy, resident=True))
    try:
        busy.save()
    except OSError:
        pass
    check("保留索引和两份正文", busy.json_path.read_bytes() == before and busy.note_path(later.id).exists())
with patch("timodesk.app.confirm", return_value=True):
    check("解除占用后重新读取", _prepare_library(busy, resident=False) and len(busy.notes) == 2)

busy.json_path.write_text("{", encoding="utf-8")
stale = Library(ROOT).load()
check("旧备份缺少新增笔记时停止恢复", not recover_library(stale, notify=False)
      and stale.json_path.read_text("utf-8") == "{" and stale.note_path(later.id).exists())
stale.json_path.unlink()
check("有正文时缺失索引不能识别为新库", bool(Library(ROOT).load().load_error))
data = json.loads(before)
data["notes"].append(data["notes"][0])
stale.json_path.write_text(json.dumps(data), encoding="utf-8")
invalid = Library(ROOT).load()
check("重复标识拒绝加载和回退", bool(invalid.load_error) and not invalid.broken_index)
stale.json_path.write_bytes(before)

# 4) 备份 zip 里没有 library.json 时不崩，返回 False
shutil.rmtree(ROOT / "backup", ignore_errors=True)
(ROOT / "backup").mkdir(parents=True, exist_ok=True)
bad = ROOT / "backup" / "timo-backup-19700101-000000.zip"
with zipfile.ZipFile(bad, "w") as z:
    z.writestr("README.txt", "not a backup")
lib2.json_path.write_text("{{{", encoding="utf-8")
lib3 = Library(ROOT).load()
res = recover_library(lib3, notify=False)
check("坏备份不伪造恢复成功", res is False and lib3.json_path.read_text("utf-8") == "{{{")
check("重启仍能识别损坏", bool(Library(ROOT).load().load_error))

print(f"\ntotal: {ok} / {ok + fail}")
sys.exit(0 if fail == 0 else 1)
