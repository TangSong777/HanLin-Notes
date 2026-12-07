"""账号密码加密：派生、加解密、迁移、落盘不落明文。"""
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, ".")

from timodesk.secrets import SecretError, SecretVault, looks_sealed, use_vault
from timodesk.settings import Settings
from timodesk.store import Library

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


root = "worklib_secret"
shutil.rmtree(root, ignore_errors=True)
settings = Settings(root)
vault = SecretVault(settings)
use_vault(vault)

# ---- 口令状态 ----
check("初始未设置", not vault.enabled)
check("初始未解锁", not vault.unlocked)
try:
    vault.seal("x", "n1")
    check("未解锁时加密应报错", False)
except SecretError:
    check("未解锁时加密应报错", True)

vault.set_password("correct-horse-9")
check("设置后 enabled", vault.enabled)
check("设置后自动解锁", vault.unlocked)
settings_text = settings.path.read_text(encoding="utf-8")
check("settings 里只有校验值，没有口令", "correct-horse-9" not in settings_text)
try:
    vault.set_password("short")
    check("口令太短被拒", False)
except SecretError:
    check("口令太短被拒", True)

# ---- 加解密 ----
sealed = vault.seal("p@ssw0rd!", "note-1")
check("密文带前缀", looks_sealed(sealed))
check("明文不出现在密文里", "p@ssw0rd!" not in sealed)
check("解回原文", vault.unseal(sealed, "note-1") == "p@ssw0rd!")
try:
    vault.unseal(sealed, "note-2")
    check("换了笔记 id 解不开", False)
except SecretError:
    check("换了笔记 id 解不开", True)
check("同内容同 id 密文稳定", vault.seal("p@ssw0rd!", "note-1") == sealed)
check("不同 id 密文不同", vault.seal("p@ssw0rd!", "note-2") != sealed)
check("空串原样返回", vault.seal("", "note-1") == "")

vault.lock()
check("锁定后不再解锁", not vault.unlocked)
try:
    vault.unseal(sealed, "note-1")
    check("锁定后解密应报错", False)
except SecretError:
    check("锁定后解密应报错", True)

check("错密码解锁失败", vault.unlock("wrong-password-1") is False)
check("对密码解锁成功", vault.unlock("correct-horse-9") is True)
check("解锁后能解旧密文", vault.unseal(sealed, "note-1") == "p@ssw0rd!")

# 换口令后旧密文解不开
vault.change_password("correct-horse-9", "another-one-8")
check("换口令后仍是解锁状态", vault.unlocked)
try:
    vault.unseal(sealed, "note-1")
    check("换口令后旧密文应解不开", False)
except SecretError:
    check("换口令后旧密文应解不开", True)
new_sealed = vault.seal("p@ssw0rd!", "note-1")
check("新口令加密的能解", vault.unseal(new_sealed, "note-1") == "p@ssw0rd!")

# ---- 库集成 ----
shutil.rmtree("worklib_secret_data", ignore_errors=True)
shutil.rmtree("worklib_secret_data", ignore_errors=True)
settings2 = Settings("worklib_secret_data")
vault2 = SecretVault(settings2)
vault2.set_password("another-one-8")
use_vault(vault2)

lib = Library("worklib_secret_data").load()
topic = lib.add_topic("账号")
note = lib.add_note(topic.id, type="account", title="某站")
note.account = "me@example.com"
note.password = "plaintext-pw"          # 模拟旧库里的明文
lib.save()

check("能数出明文条数", lib.plaintext_password_count() == 1)
changed = lib.seal_passwords(vault2)
check("迁移了 1 条", changed == 1)
check("迁移后明文没了", lib.plaintext_password_count() == 0)
check("密码字段变成密文", looks_sealed(lib.notes[note.id].password))
check("内存里留着明文", lib.notes[note.id].password_plain == "plaintext-pw")
check("迁移幂等", lib.seal_passwords(vault2) == 0)

raw = json.loads(Path("worklib_secret_data/library.json").read_text(encoding="utf-8"))
saved = next(n for n in raw["notes"] if n["id"] == note.id)
check("落盘没有明文", "plaintext-pw" not in json.dumps(raw))
check("落盘没有 password_plain", "password_plain" not in saved)
check("落盘是密文", looks_sealed(saved["password"]))
check("账号名仍是明文", saved["account"] == "me@example.com")

reloaded = Library("worklib_secret_data").load()
check("重载后能解回密码", vault2.unseal(reloaded.notes[note.id].password, note.id) == "plaintext-pw")

lib.set_note_password(note.id, "brand-new-pw", vault2)
check("写入新密码", vault2.unseal(lib.notes[note.id].password, note.id) == "brand-new-pw")
lib.set_note_password(note.id, "", vault2)
check("清空密码", lib.notes[note.id].password == "")

# ---- 安全扫描豁免密文 ----
from timodesk.sync import find_unsafe_content

lib.notes[note.id].password = vault2.seal("pw-for-scan", note.id)
lib.save()
hits = find_unsafe_content(lib)
check("密文不被当成明文泄漏", not hits)

lib.notes[note.id].password = "plain-visible"
lib.save()
hits = find_unsafe_content(lib)
check("明文会被拦下", any(h.get("field", "").endswith("password") for h in hits))

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
