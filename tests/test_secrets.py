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

def _rekey_rejected(lib, vault):
    try:
        lib.rekey_passwords(vault, "wrong-password", "another-pass-2028")
    except SecretError:
        return True
    return False


print("\n== 换解析密码：旧密文要跟着重加密 ==")
work2 = Path("worklib_rekey")
shutil.rmtree(work2, ignore_errors=True)
work2.mkdir()
lib2 = Library(work2).load()
topic2 = lib2.add_topic("账号")
r1 = lib2.add_note(topic2.id, "account", "", title="r1")
r2 = lib2.add_note(topic2.id, "account", "", title="r2")
empty = lib2.add_note(topic2.id, "account", "", title="空")
vault_a = SecretVault(Settings(work2))
vault_a.set_password("first-pass-2026")
use_vault(vault_a)
lib2.notes[r1.id].password = vault_a.seal("RA1!", r1.id)
lib2.notes[r2.id].password = vault_a.seal("RB2@", r2.id)
lib2.save()
check("换密前能解开", vault_a.unseal(lib2.notes[r1.id].password, r1.id) == "RA1!")

# 一条用别的密钥加密的密文（模拟早期版本/别处导入），换密时不能把它清空
alien = SecretVault(Settings(work2 / "other"))
alien.set_password("someone-else-pw")
lib2.notes[r2.id].password = alien.seal("RB2@", r2.id)
lib2.save()

count = lib2.rekey_passwords(vault_a, "first-pass-2026", "second-pass-2027")
print(f"   （实际重加密 {count} 条）")
check("重加密了 1 条（解不开的那条不碰）", count == 1)

vault_b = SecretVault(Settings(work2))
check("新口令可用", vault_b.verify("second-pass-2027"))
check("旧口令失效", not vault_b.verify("first-pass-2026"))
vault_b.unlock("second-pass-2027")
reloaded = Library(work2).load()
check("换密后旧密文仍能解出新口令", vault_b.unseal(reloaded.notes[r1.id].password, r1.id) == "RA1!")
check("解不开的那条保持原样（不丢）", looks_sealed(reloaded.notes[r2.id].password))
check("空密码仍是空", reloaded.notes[empty.id].password == "")
raw2 = (work2 / "library.json").read_text(encoding="utf-8")
check("落盘没有明文", "RA1!" not in raw2)
check("错口令换密被拒", _rekey_rejected(lib2, vault_b))
shutil.rmtree(work2, ignore_errors=True)

print("\n== 忘记口令的救命通道：清掉密文、重设口令 ==")
work3 = Path("worklib_reset")
shutil.rmtree(work3, ignore_errors=True)
work3.mkdir()
lib3 = Library(work3).load()
t3 = lib3.add_topic("账号")
c1 = lib3.add_note(t3.id, "account", "", title="c1")
c1.account = "keep-me@example.com"
c1.remark = "备注留着"
vault_c = SecretVault(Settings(work3))
vault_c.set_password("forgotten-pass-2026")
use_vault(vault_c)
lib3.notes[c1.id].password = vault_c.seal("C1secret", c1.id)
lib3.save()
check("有 1 条密文", lib3.sealed_password_count() == 1)

vault_c.forget()
check("forget 后不再启用", not vault_c.enabled)
dropped = lib3.drop_sealed_passwords()
check("清掉 1 条", dropped == 1)
check("密码已空", lib3.notes[c1.id].password == "")
check("账号名还在", lib3.notes[c1.id].account == "keep-me@example.com")
check("备注还在", lib3.notes[c1.id].remark == "备注留着")
check("没有残留密文", lib3.sealed_password_count() == 0)
reloaded3 = Library(work3).load()
check("落盘也没有残留", reloaded3.notes[c1.id].password == "")
check("清完仍可重新设口令", SecretVault(Settings(work3)).set_password("fresh-pass-2027") is None)
shutil.rmtree(work3, ignore_errors=True)

# ---- 已启用时不许静默覆盖校验值 ----
import tempfile as _tf

_vdir = _tf.mkdtemp(prefix="worklib_secret_guard_")
_vs = SecretVault(Settings(_vdir))
_vs.set_password("guard-pass-2026")
try:
    _vs.set_password("another-pass-2026")
    check("已启用时 set_password 被拒", False)
except SecretError:
    check("已启用时 set_password 被拒", True)
check("被拒后旧密码仍然有效", _vs.verify("guard-pass-2026"))
_vs.set_password("another-pass-2026", replace=True)
check("显式 replace 可以覆盖", _vs.verify("another-pass-2026"))
check("覆盖后旧密码失效", not _vs.verify("guard-pass-2026"))
shutil.rmtree(_vdir, ignore_errors=True)

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)
