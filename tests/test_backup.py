"""备份模块：创建、到期判断、保留份数、恢复。"""
import sys
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, ".")
from PyQt5.QtWidgets import QApplication

from timodesk import backup
from timodesk.store import Library

app = QApplication(sys.argv)
root = Path("worklib_backup")
import shutil
shutil.rmtree(root, ignore_errors=True)
lib = Library(root).load()
t = lib.add_topic("备份测试")
n = lib.add_note(t.id, "note", content="第一版内容")
lib.save()

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


# 1. 从未备份 → 到期
check("首次判断为到期", backup.due(lib))

# 2. 创建备份
p = backup.create(lib)
check("备份文件存在", p.exists())
check("备份在 backup 目录", p.parent.name == "backup")
check("zip 里有 library.json", "library.json" in __import__("zipfile").ZipFile(p).namelist())
check("zip 里有笔记正文", f"notes/{n.id}.md" in __import__("zipfile").ZipFile(p).namelist())

# 3. 刚备份 → 不到期
check("刚备份不到期", not backup.due(lib))

# 4. 列出来
items = backup.list_all(root)
check("列表 1 份", len(items) == 1)
check("列表含路径与时间", items[0]["path"] == p and items[0]["size"] > 0)

# 5. 改内容后恢复
lib.set_content(n.id, "改坏的内容")
lib.save()
check("改动已生效", lib.content(n.id) == "改坏的内容")
backup.restore(lib, p)
check("恢复后正文回滚", lib.content(n.id) == "第一版内容")
check("恢复前留了现场备份", len(backup.list_all(root)) >= 2)

# 6. 恢复后库仍可用
check("笔记仍在", n.id in lib.notes)
check("主题仍在", t.id in lib.topics)

# 7. 轻备份与完整备份分开保留：前者 5 份，后者 2 份
for i in range(9):
    backup.create(lib, stamp=f"2020010{i % 9 + 1}-1200{i:02d}", include_attachments=False)
lights = [it for it in backup.list_all(root) if not it["full"]]
fulls = [it for it in backup.list_all(root) if it["full"]]
check("轻备份只留 5 份", len(lights) == 5)
check("完整备份只留 2 份", len(fulls) == 2)
check("有完整备份时不再需要新的完整备份", not backup.need_full(lib.root))

# 8. 自动备份同时保护附件
att = lib.root / "attachments"
att.mkdir(exist_ok=True)
(att / "x.jpg").write_bytes(b"fake")
p2 = backup.create(lib, stamp="20301231-235959")
with __import__("zipfile").ZipFile(p2) as archive:
    check("备份保留原始附件字节", archive.read("attachments/x.jpg") == b"fake")

# 9. 备份要带上解析密码的校验值（否则换机器恢复后 HLP1: 密文解不开）
from timodesk.secrets import SecretVault
from timodesk.settings import Settings

settings = Settings(lib.root)
vault = SecretVault(settings)
vault.set_password("backup-pass-2026")
acc = lib.add_note(t.id, "account", content="")
acc.account = "user@example.com"
lib.set_note_password(acc.id, "s3cret", vault)
lib.save()

p3 = backup.create(lib, stamp="20310101-010101")
with __import__("zipfile").ZipFile(p3) as archive:
    names = set(archive.namelist())
    sealed = b"HLP1:" in archive.read("library.json")
check("备份里有 settings.json", "settings.json" in names)
check("备份里有密文 password", sealed)

# 10. 恢复到「没有解析密码校验值」的库：校验值要跟着回来
fresh = Path("worklib_backup_fresh")
shutil.rmtree(fresh, ignore_errors=True)
lib2 = Library(fresh).load()
backup.restore(lib2, p3)
carried = Settings(fresh)
check("恢复后带回 vault_verify", bool(carried.get("vault_verify")))
vault2 = SecretVault(carried)
check("恢复后原密码能解锁", vault2.unlock("backup-pass-2026"))
restored = lib2.load()
note2 = next(n for n in restored.notes.values() if n.type == "account")
check("恢复后密码能解回明文", vault2.unseal(note2.password, note2.id) == "s3cret")

# 11. 目标已有自己的解析密码时不覆盖
Settings(fresh).set("vault_verify", "keep-me")
backup.restore(lib2, p3)
check("已有的 vault_verify 不被覆盖", Settings(fresh).get("vault_verify") == "keep-me")

# 12. 未加密的备份恢复到加密库：清单要去掉，否则正文解不开
py = backup.create(lib, stamp="20310202-020202")
enc = Path("worklib_backup_enc")
shutil.rmtree(enc, ignore_errors=True)
lib3 = Library(enc).load()
t3 = lib3.add_topic("加密测试")
lib3.add_note(t3.id, "note", content="明文内容")
lib3.save()
from timodesk.vault import Vault as DataVault
DataVault(enc).init("data-vault-pass")
check("加密后清单存在", (enc / "vault.json").is_file())
backup.restore(lib3, py)
check("未加密备份恢复后清单被清掉", not (enc / "vault.json").exists())
lib3.load()
bodies = [(lib3.content(x.id) or "").strip() for x in lib3.notes.values()]
check("恢复后库能正常读", bool(bodies) and any(bodies))

# 打包过程中修改已读文件，不能发布混合了两版正文和索引的压缩包。
from timodesk.app import _schedule_backup

root = root / "concurrent"
lib = Library(root).load()
n = lib.add_note(lib.add_topic("并发备份").id, content="备份开始时的正文")
started = threading.Event()
resume = threading.Event()
original_add = backup._add
attempts = []


def pause_after_body(z, path, name):
    original_add(z, path, name)
    if name == f"notes/{n.id}.md":
        attempts.append(threading.current_thread())
        if len(attempts) == 1:
            started.set()
            assert resume.wait(5)


with patch.object(backup, "_add", side_effect=pause_after_body):
    _schedule_backup(lib)
    try:
        assert started.wait(5)
        check("自动备份在后台压缩", attempts[0] is not threading.current_thread())
        lib.set_content(n.id, "并发编辑后的完整正文")
        lib.touch(n.id)
        lib.save()
    finally:
        resume.set()
        app.aboutToQuit.emit()
check("源文件变化时重做一次", len(attempts) == 2)
check("已回收过期临时包", not list((root / "backup").glob("*.tmp")))
with zipfile.ZipFile(backup.list_all(root)[0]["path"]) as archive:
    check("退出前已写入同一版正文和索引",
          archive.read(f"notes/{n.id}.md") == lib.note_path(n.id).read_bytes()
          and archive.read("library.json") == lib.json_path.read_bytes())

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
